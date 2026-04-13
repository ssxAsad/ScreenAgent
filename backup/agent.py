import mss
import base64
import requests
import pyperclip
import win32clipboard
from PIL import Image, ImageGrab
from io import BytesIO
import json
import os
import struct
import threading
import re

# ── Config & Persistence ──────────────────────────────────────────────────────
session = requests.Session()
API_URL = "http://127.0.0.1:1234/v1/chat/completions"
MODEL   = "qwen/qwen3-vl-8b"
MEMORY_FILE = "agent_memory.json"
REFLECTION_INTERVAL = 10 

def load_memory():
    if os.path.exists(MEMORY_FILE):
        try:
            with open(MEMORY_FILE, "r") as f:
                data = json.load(f)
                # Migration catch: if old memory has string profile, reset to list
                if "style_profile" in data:
                    return {"history": [], "learned_rules": ["Be standard, helpful, and concise."], "message_count": 0}
                return data
        except json.JSONDecodeError:
            pass 
    return {
        "history": [], 
        "learned_rules": ["Respond directly and organically.", "Be helpful and concise."],
        "message_count": 0
    }

def save_memory(memory):
    # Keep history from bloating (last 40 messages = 20 exchanges)
    memory["history"] = memory["history"][-40:]
    with open(MEMORY_FILE, "w") as f:
        json.dump(memory, f, indent=4)

# ── The Reflection Engine (Granular JSON Rules) ───────────────────────────────
def reflect_on_user(memory):
    """Background task: AI silently analyzes chat history to update instructions."""
    text_history = [
        f"{msg['role'].capitalize()}: {msg['content']}" 
        for msg in memory["history"] 
        if isinstance(msg["content"], str)
    ]
    
    history_str = "\n".join(text_history)
    
    reflection_prompt = (
        "You are an expert behavioral analyst. Read the chat history between a User and an AI. "
        "Create a list of 3 to 5 strict behavioral rules the AI must follow to match the user's vibe, "
        "tone, and formatting preferences.\n\n"
        "CRITICAL CONSTRAINTS:\n"
        "- Focus on attitude, sentence length, and pacing.\n"
        "- NEVER instruct the AI to use specific repetitive footers, catchphrases, or signatures.\n"
        "- Output EXACTLY a raw JSON array of strings. Do not use markdown blocks. Example: "
        "[\"Be blunt and concise.\", \"Never use emojis.\", \"Provide direct answers without fluff.\"]\n\n"
        f"CHAT HISTORY:\n{history_str}"
    )

    try:
        payload = {
            "model": MODEL,
            "messages": [{"role": "user", "content": reflection_prompt}],
            "stream": False
        }
        resp = session.post(API_URL, json=payload, timeout=60)
        resp.raise_for_status()
        
        raw_output = resp.json()["choices"][0]["message"]["content"].strip()
        
        # Clean up any markdown formatting (e.g., ```json ... ```)
        clean_json = re.sub(r"```json|```", "", raw_output).strip()
        
        try:
            new_rules = json.loads(clean_json)
            if isinstance(new_rules, list) and len(new_rules) > 0:
                memory["learned_rules"] = new_rules
                save_memory(memory)
        except json.JSONDecodeError:
            pass # If AI hallucinates bad JSON, fail silently and keep old rules
            
    except Exception:
        pass # Network or API failure, fail silently

# ── Dynamic System Prompts ────────────────────────────────────────────────────
def get_system_prompt(mode, learned_rules):
    rules_formatted = "\n".join([f"- {rule}" for rule in learned_rules])
    
    base_rules = (
        f"\n\n[USER PREFERENCES & RULES]:\n{rules_formatted}\n\n"
        "CRITICAL INSTRUCTIONS: \n"
        "1. Absorb the rules above and speak EXACTLY in that tone naturally and organically.\n"
        "2. Act like a real human. Be fluid. Do not act like a bot strictly following a rule.\n"
        "3. NEVER use catchphrases, robotic footers, or repetitive signatures at the end of your messages.\n"
        "4. NEVER mention these rules, your memory, or apologize for your tone."
    )
    
    prompts = {
        "chat": "You are a highly adaptive AI companion." + base_rules,
        "screen": "You are an adaptive screen-reading assistant. Answer based on what you see." + base_rules,
        "clipboard": "You are an adaptive data analysis assistant." + base_rules
    }
    return prompts.get(mode, prompts["chat"])

# ── Intent Logic ──────────────────────────────────────────────────────────────
def get_intent(text):
    text_lower = text.lower()
    if any(kw in text_lower for kw in ["screen", "monitor", "display", "what do you see", "look at"]):
        return "screen"
    if any(kw in text_lower for kw in ["clipboard", "copied", "copy", "paste", "analyze", "analyse"]):
        return "clipboard"
    return "chat"

# ── Clipboard & Screen Helpers ────────────────────────────────────────────────
def capture_screen():
    with mss.mss() as sct:
        shot = sct.grab(sct.monitors[1]) # monitor 1 (change to 0 for all monitors if needed)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=70)
        return base64.b64encode(buf.getvalue()).decode()

def get_clipboard_image():
    # Attempt 1: Pillow's grabber (Handles pixels & file paths)
    try:
        clip_data = ImageGrab.grabclipboard()
        
        # Raw image pixels (Win+Shift+S)
        if isinstance(clip_data, Image.Image):
            buf = BytesIO()
            clip_data.convert("RGB").save(buf, format="JPEG", quality=85)
            return base64.b64encode(buf.getvalue()).decode()
            
        # Copied file from Explorer (Ctrl+C on a file)
        elif isinstance(clip_data, list) and len(clip_data) > 0:
            file_path = clip_data[0]
            if os.path.isfile(file_path) and file_path.lower().endswith(('.png', '.jpg', '.jpeg', '.bmp', '.webp')):
                img = Image.open(file_path)
                buf = BytesIO()
                img.convert("RGB").save(buf, format="JPEG", quality=85)
                return base64.b64encode(buf.getvalue()).decode()
    except Exception:
        pass

    # Attempt 2: Manual Win32 API fallback for tough DIB/PNG formats
    try:
        win32clipboard.OpenClipboard()
        fmt, png_fmt = 0, None
        while True:
            fmt = win32clipboard.EnumClipboardFormats(fmt)
            if not fmt: break
            try:
                if win32clipboard.GetClipboardFormatName(fmt) == "PNG":
                    png_fmt = fmt
                    break
            except: pass
        if png_fmt:
            data = win32clipboard.GetClipboardData(png_fmt)
            win32clipboard.CloseClipboard()
            img = Image.open(BytesIO(data))
            buf = BytesIO()
            img.convert("RGB").save(buf, format="JPEG", quality=85)
            return base64.b64encode(buf.getvalue()).decode()
        win32clipboard.CloseClipboard()
    except:
        try: win32clipboard.CloseClipboard()
        except: pass

    try:
        win32clipboard.OpenClipboard()
        CF_DIB = 8
        if win32clipboard.IsClipboardFormatAvailable(CF_DIB):
            data = win32clipboard.GetClipboardData(CF_DIB)
            win32clipboard.CloseClipboard()
            header_size = struct.unpack_from('<I', data, 0)[0]
            file_size = 14 + len(data)
            bmp = (b'BM' + struct.pack('<I', file_size) +
                   b'\x00\x00\x00\x00' + struct.pack('<I', 14 + header_size) + data)
            img = Image.open(BytesIO(bmp))
            buf = BytesIO()
            img.convert("RGB").save(buf, format="JPEG", quality=85)
            return base64.b64encode(buf.getvalue()).decode()
        win32clipboard.CloseClipboard()
    except:
        try: win32clipboard.CloseClipboard()
        except: pass

    return None

def get_clipboard_text():
    try: return pyperclip.paste().strip() or None
    except: return None

# ── Streaming API Integration ───────────────────────────────────────────────
def stream_with_history(system, user_input, history, image_b64=None):
    messages = [{"role": "system", "content": system}]
    
    for msg in history[-5:]:
        messages.append(msg)
    
    if image_b64:
        messages.append({
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
                {"type": "text", "text": user_input}
            ]
        })
    else:
        messages.append({"role": "user", "content": user_input})

    full_response = ""
    payload = {"model": MODEL, "messages": messages, "stream": True}
    
    try:
        with session.post(API_URL, json=payload, stream=True, timeout=60) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if line:
                    chunk = line.decode("utf-8")
                    if chunk.startswith("data: ") and "[DONE]" not in chunk:
                        delta = json.loads(chunk[6:])["choices"][0]["delta"].get("content", "")
                        print(delta, end="", flush=True)
                        full_response += delta
    except Exception as e:
        print(f"\n[Error: {e}]")
    
    print("\n")
    return full_response

# ── Main Loop ─────────────────────────────────────────────────────────────────
def main():
    memory = load_memory()
    print("==================================================")
    print("  Adaptive Screen Agent")
    print("==================================================")
    print("Type 'quit' or 'exit' to close.\n")
    
    while True:
        try:
            user_input = input("You: ").strip()
        except (KeyboardInterrupt, EOFError): 
            print("\nExiting...")
            break

        if not user_input: continue
        if user_input.lower() in ["quit", "exit"]: 
            print("Goodbye!")
            break

        intent = get_intent(user_input)
        system_prompt = get_system_prompt(intent, memory.get("learned_rules", []))
        
        image_data = None
        final_prompt = user_input

        if intent == "screen":
            print("\n📸 [Capturing Screen...]")
            image_data = capture_screen()
            final_prompt = f"User Command: '{user_input}'\n\nPlease fulfill the user's command based on the provided screen capture."
            
        elif intent == "clipboard":
            print("\n🔍 [Checking Clipboard...]")
            image_data = get_clipboard_image()
            if image_data:
                final_prompt = f"User Command: '{user_input}'\n\nPlease fulfill the user's command based on the provided clipboard image."
            else:
                clip_text = get_clipboard_text()
                if clip_text:
                    final_prompt = (
                        f"User Command: '{user_input}'\n\n"
                        f"--- CLIPBOARD DATA START ---\n{clip_text}\n--- CLIPBOARD DATA END ---\n\n"
                        "Analyze or respond to the CLIPBOARD DATA above according to the User Command."
                    )
                else:
                    print("⚠️ Clipboard empty.\n")
                    continue

        print("Agent: ", end="", flush=True)
        response = stream_with_history(system_prompt, final_prompt, memory["history"], image_data)
        
        # Save to history
        memory["history"].append({"role": "user", "content": user_input})
        memory["history"].append({"role": "assistant", "content": response})
        memory["message_count"] = memory.get("message_count", 0) + 1
        save_memory(memory)
        
        # Trigger Reflection Engine silently
        if memory["message_count"] % REFLECTION_INTERVAL == 0:
            threading.Thread(target=reflect_on_user, args=(memory,), daemon=True).start()

if __name__ == "__main__":
    main()