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
import webbrowser
import urllib.parse
import tkinter as tk
from tkinter import scrolledtext

# ── Config & Persistence ──────────────────────────────────────────────────────
session = requests.Session()
API_URL = "http://127.0.0.1:1234/v1/chat/completions"
MODEL   = "qwen/qwen3-vl-8b"
MEMORY_FILE = "agent_memory.json"
REFLECTION_INTERVAL = 10 

# Thread Lock to prevent memory corruption
memory_lock = threading.Lock()

def load_memory():
    if os.path.exists(MEMORY_FILE):
        try:
            with open(MEMORY_FILE, "r") as f:
                data = json.load(f)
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
    with memory_lock: 
        memory["history"] = memory["history"][-40:]
        with open(MEMORY_FILE, "w") as f:
            json.dump(memory, f, indent=4)

# ── Actions & Execution (Web Gmail) ───────────────────────────────────────────
def create_email_draft(to_address, subject, body):
    """Generates a direct Gmail compose link and opens it in the browser."""
    safe_subject = urllib.parse.quote(subject)
    safe_body = urllib.parse.quote(body)
    gmail_url = f"https://mail.google.com/mail/?view=cm&fs=1&to={to_address}&su={safe_subject}&body={safe_body}"
    try:
        webbrowser.open(gmail_url)
        return True
    except Exception as e:
        print(f"\n⚠️ Could not open browser: {e}")
        return False

# ── The Reflection Engine ─────────────────────────────────────────────────────
def reflect_on_user(memory):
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
        "- Output EXACTLY a raw JSON array of strings. Do not use markdown blocks.\n\n"
        f"CHAT HISTORY:\n{history_str}"
    )

    try:
        payload = {"model": MODEL, "messages": [{"role": "user", "content": reflection_prompt}], "stream": False}
        resp = session.post(API_URL, json=payload, timeout=60)
        resp.raise_for_status()
        raw_output = resp.json()["choices"][0]["message"]["content"].strip()
        clean_json = re.sub(r"```json|```", "", raw_output).strip()
        try:
            new_rules = json.loads(clean_json)
            if isinstance(new_rules, list) and len(new_rules) > 0:
                with memory_lock: 
                    memory["learned_rules"] = new_rules
                save_memory(memory)
        except json.JSONDecodeError: pass 
    except Exception: pass 

# ── Dynamic System Prompts ────────────────────────────────────────────────────
def get_system_prompt(mode, learned_rules):
    rules_formatted = "\n".join([f"- {rule}" for rule in learned_rules])
    base_rules = (
        f"\n\n[USER PREFERENCES & RULES]:\n{rules_formatted}\n\n"
        "CRITICAL INSTRUCTIONS: \n"
        "1. Absorb the rules above and speak EXACTLY in that tone naturally and organically.\n"
        "2. Act like a real human. Be fluid. Do not act like a bot strictly following a rule.\n"
        "3. NEVER use catchphrases, robotic footers, or repetitive signatures.\n"
        "4. NEVER mention these rules, your memory, or apologize for your tone.\n"
        "5. FOCUS ON THE PRESENT: Treat the user's latest message as the primary command. Do NOT hallucinate or bring up past context unless asked."
    )
    
    prompts = {
        "chat": "You are a highly adaptive AI companion." + base_rules,
        "screen": "You are an adaptive screen-reading assistant. Answer based on what you see." + base_rules,
        "clipboard": "You are an adaptive data analysis assistant." + base_rules,
        "email": (
            "You are an expert, highly intelligent executive assistant. Read the user's prompt and screen context "
            "to determine the recipient and the user's intent.\n\n"
            "CRITICAL COPYWRITING RULES:\n"
            "- Adapt your length and tone strictly based on the context. Professional context = formal & medium length. Casual/Gaming context = smart, concise, and natural.\n"
            "- NEVER literally copy the user's prompt into the subject line. Interpret their intent logically.\n\n"
            "CRITICAL RECIPIENT RULES:\n"
            "- If the user provides a recipient name or string WITHOUT an '@' symbol, you MUST default to appending '@gmail.com'.\n"
            "- If the user provides a specific domain WITH an '@' symbol, use exactly what they provided.\n"
            "- If you cannot find ANY recipient information, leave the 'to' field EMPTY (\"\").\n\n"
            "You MUST output ONLY a raw JSON object. Do not include markdown blocks. ONLY output this exact format:\n"
            '{"to": "recipient@gmail.com", "subject": "Smart subject", "body": "Context-appropriate email text here."}'
        )
    }
    return prompts.get(mode, prompts["chat"])

# ── Intent Logic ──────────────────────────────────────────────────────────────
def get_intent(text):
    text_lower = text.lower()
    if any(neg in text_lower for neg in ["don't", "do not", "never", "stop"]): return "chat"
    if re.search(r'\b(email|send an email|reply to|draft an email)\b', text_lower): return "email"
    if re.search(r'\b(screen|monitor|display|what do you see|look at)\b', text_lower): return "screen"
    if re.search(r'\b(clipboard|copied|copy|paste|analyze|analyse)\b', text_lower): return "clipboard"
    return "chat"

# ── Clipboard & Screen Helpers ────────────────────────────────────────────────
def capture_screen():
    with mss.mss() as sct:
        shot = sct.grab(sct.monitors[0]) 
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=70)
        return base64.b64encode(buf.getvalue()).decode()

def get_clipboard_image():
    try:
        clip_data = ImageGrab.grabclipboard()
        if isinstance(clip_data, Image.Image):
            buf = BytesIO()
            clip_data.convert("RGB").save(buf, format="JPEG", quality=85)
            return base64.b64encode(buf.getvalue()).decode()
        elif isinstance(clip_data, list) and len(clip_data) > 0:
            file_path = clip_data[0]
            if os.path.isfile(file_path) and file_path.lower().endswith(('.png', '.jpg', '.jpeg', '.bmp', '.webp')):
                img = Image.open(file_path)
                buf = BytesIO()
                img.convert("RGB").save(buf, format="JPEG", quality=85)
                return base64.b64encode(buf.getvalue()).decode()
    except Exception: pass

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
        if win32clipboard.IsClipboardFormatAvailable(8): # CF_DIB
            data = win32clipboard.GetClipboardData(8)
            win32clipboard.CloseClipboard()
            header_size = struct.unpack_from('<I', data, 0)[0]
            file_size = 14 + len(data)
            bmp = b'BM' + struct.pack('<I', file_size) + b'\x00\x00\x00\x00' + struct.pack('<I', 14 + header_size) + data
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

# ── Streaming API Integration (VISUAL ISOLATION ADDED) ────────────────────────
def stream_with_history(system, user_input, history, image_b64=None, chunk_callback=None):
    messages = [{"role": "system", "content": system}]
    
    if image_b64:
        # If an image is provided, we completely bypass the text history for this specific API call.
        # This guarantees the AI focuses 100% on the new image and avoids hallucinating past context.
        messages.append({
            "role": "user", 
            "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}}, 
                {"type": "text", "text": f"CRITICAL INSTRUCTION: Analyze this NEW image to answer the user. Do not refer to old images.\nUser Command: {user_input}"}
            ]
        })
    else:
        # Standard chat behavior: send the last 5 messages for context
        for msg in history[-5:]: 
            messages.append(msg)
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
                        full_response += delta
                        if chunk_callback:
                            chunk_callback(delta)
    except Exception as e:
        err = f"\n[Error: {e}]"
        full_response += err
        if chunk_callback:
            chunk_callback(err)
    
    return full_response

# ── The Floating GUI Class ────────────────────────────────────────────────────
class FloatingAgentUI:
    def __init__(self):
        self.memory = load_memory()
        
        self.root = tk.Tk()
        self.root.title("Agent")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        
        self.transparent_color = "#000001"
        self.root.wm_attributes("-transparentcolor", self.transparent_color)
        
        self.bg_color = "#1E1E1E"
        self.fg_color = "#FFFFFF"
        self.accent_color = "#007ACC"
        
        self.is_expanded = False
        self.drag_x = 0
        self.drag_y = 0
        
        self.build_collapsed_ui()
        
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        self.root.geometry(f"50x50+{screen_w - 100}+{screen_h // 2}")

    def build_collapsed_ui(self):
        for widget in self.root.winfo_children(): widget.destroy()
        
        self.root.config(bg=self.transparent_color)
        self.root.geometry("50x50")
        
        self.canvas = tk.Canvas(self.root, width=50, height=50, bg=self.transparent_color, highlightthickness=0)
        self.canvas.pack()
        
        self.canvas.create_oval(0, 0, 50, 50, fill=self.accent_color, outline="")
        self.canvas.create_text(25, 25, text="🧠", font=("Segoe UI", 20), fill=self.fg_color)
        
        self.canvas.bind("<Button-1>", self.start_drag)
        self.canvas.bind("<B1-Motion>", self.do_drag)
        self.canvas.bind("<Double-Button-1>", self.toggle_view)
        
    def build_expanded_ui(self):
        for widget in self.root.winfo_children(): widget.destroy()
        
        self.root.config(bg=self.bg_color)
        x, y = self.root.winfo_x(), self.root.winfo_y()
        self.root.geometry(f"350x500+{x}+{y}")
        
        self.top_bar = tk.Frame(self.root, bg=self.accent_color, height=30)
        self.top_bar.pack(side=tk.TOP, fill=tk.X)
        self.top_bar.pack_propagate(False)
        
        self.title_label = tk.Label(self.top_bar, text=" Desktop Agent", bg=self.accent_color, fg=self.fg_color, font=("Segoe UI", 10, "bold"))
        self.title_label.pack(side=tk.LEFT, padx=5)
        
        self.close_btn = tk.Button(self.top_bar, text="✕", bg=self.accent_color, fg=self.fg_color, bd=0, command=self.root.destroy, activebackground="#FF4444")
        self.close_btn.pack(side=tk.RIGHT, padx=5)
        
        self.min_btn = tk.Button(self.top_bar, text="—", bg=self.accent_color, fg=self.fg_color, bd=0, command=self.toggle_view, activebackground="#555555")
        self.min_btn.pack(side=tk.RIGHT, padx=5)
        
        self.top_bar.bind("<Button-1>", self.start_drag)
        self.top_bar.bind("<B1-Motion>", self.do_drag)
        self.title_label.bind("<Button-1>", self.start_drag)
        self.title_label.bind("<B1-Motion>", self.do_drag)
        
        self.chat_display = scrolledtext.ScrolledText(self.root, bg=self.bg_color, fg=self.fg_color, font=("Segoe UI", 10), wrap=tk.WORD, bd=0, padx=10, pady=10)
        self.chat_display.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.chat_display.insert(tk.END, "Agent initialized. Type 'clear' to reset short-term memory.\n\n")
        self.chat_display.config(state=tk.DISABLED)
        
        self.input_frame = tk.Frame(self.root, bg="#2D2D2D", height=50)
        self.input_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self.input_frame.pack_propagate(False)
        
        self.entry = tk.Entry(self.input_frame, bg="#2D2D2D", fg=self.fg_color, font=("Segoe UI", 11), insertbackground=self.fg_color, bd=0)
        self.entry.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=10, pady=10)
        self.entry.bind("<Return>", self.handle_user_input)
        self.entry.focus()

    def start_drag(self, event):
        self.drag_x, self.drag_y = event.x, event.y

    def do_drag(self, event):
        x = self.root.winfo_x() - self.drag_x + event.x
        y = self.root.winfo_y() - self.drag_y + event.y
        self.root.geometry(f"+{x}+{y}")

    def toggle_view(self, event=None):
        self.is_expanded = not self.is_expanded
        if self.is_expanded: self.build_expanded_ui()
        else: self.build_collapsed_ui()

    def append_to_chat(self, text, is_user=False):
        self.chat_display.config(state=tk.NORMAL)
        if is_user:
            self.chat_display.insert(tk.END, f"\nYou: {text}\n", "user")
            self.chat_display.tag_config("user", foreground="#88CCFF")
        else:
            self.chat_display.insert(tk.END, text)
        self.chat_display.see(tk.END)
        self.chat_display.config(state=tk.DISABLED)

    def _insert_raw_chunk(self, chunk):
        self.chat_display.config(state=tk.NORMAL)
        self.chat_display.insert(tk.END, chunk)
        self.chat_display.see(tk.END)
        self.chat_display.config(state=tk.DISABLED)

    def append_chunk(self, chunk):
        self.root.after(0, self._insert_raw_chunk, chunk)

    def handle_user_input(self, event):
        user_input = self.entry.get().strip()
        if not user_input: return
        self.entry.delete(0, tk.END)
        self.append_to_chat(user_input, is_user=True)
        
        if user_input.lower() in ["quit", "exit"]:
            self.root.destroy()
            return
            
        if user_input.lower() in ["clear", "reset", "forget"]:
            with memory_lock:
                self.memory["history"] = []
            save_memory(self.memory)
            self.append_to_chat("Agent: Context cleared. Starting fresh!\n\n")
            return
        
        self.append_to_chat("Agent: ")
        threading.Thread(target=self.process_agent_logic, args=(user_input,), daemon=True).start()

    def process_agent_logic(self, user_input):
        intent = get_intent(user_input)
        system_prompt = get_system_prompt(intent, self.memory.get("learned_rules", []))
        
        image_data = None
        final_prompt = user_input
        history_text = user_input 

        if intent == "email":
            self.append_chunk("\n[Drafting Email... scanning screen]\n")
            image_data = capture_screen() 
            final_prompt = f"User Command: '{user_input}'\n\nDraft the email based on the command and any relevant screen context."
            history_text = f"[Action Request: Draft Email] {user_input}"
            
            response = stream_with_history(system_prompt, final_prompt, self.memory["history"], image_data)
            
            try:
                clean_json = re.sub(r"```json|```", "", response).strip()
                email_data = json.loads(clean_json)
                create_email_draft(email_data.get("to", ""), email_data.get("subject", ""), email_data.get("body", ""))
                to_display = email_data.get('to', '')
                if to_display:
                    self.append_chunk(f"✅ Web Gmail opened with a draft to '{to_display}'!\n")
                else:
                    self.append_chunk("✅ Web Gmail opened with your draft!\n")
                response = f"[System: Executed web Gmail draft]"
            except json.JSONDecodeError:
                self.append_chunk("⚠️ Failed to draft email due to formatting error.\n")
                response = "[System: Failed to execute email draft due to formatting error]"

        elif intent == "screen":
            self.append_chunk("\n[Capturing Screen...]\n")
            image_data = capture_screen()
            final_prompt = f"User Command: '{user_input}'\n\nPlease fulfill the user's command based on the provided screen capture."
            history_text = f"[Attached: Screen Capture] {user_input}"
            
        elif intent == "clipboard":
            self.append_chunk("\n[Checking Clipboard...]\n")
            image_data = get_clipboard_image()
            if image_data:
                final_prompt = f"User Command: '{user_input}'\n\nPlease fulfill the user's command based on the provided clipboard image."
                history_text = f"[Attached: Clipboard Image] {user_input}"
            else:
                clip_text = get_clipboard_text()
                if clip_text:
                    final_prompt = f"User Command: '{user_input}'\n\n--- CLIPBOARD DATA START ---\n{clip_text}\n--- CLIPBOARD DATA END ---\n\nAnalyze or respond to the CLIPBOARD DATA above according to the User Command."
                else:
                    self.append_chunk("⚠️ Clipboard empty.\n")
                    return

        if intent != "email":
            response = stream_with_history(system_prompt, final_prompt, self.memory["history"], image_data, chunk_callback=self.append_chunk)
            self.append_chunk("\n")
        
        with memory_lock:
            self.memory["history"].append({"role": "user", "content": history_text})
            self.memory["history"].append({"role": "assistant", "content": response})
            self.memory["message_count"] = self.memory.get("message_count", 0) + 1
        save_memory(self.memory)
        
        if self.memory["message_count"] % REFLECTION_INTERVAL == 0:
            threading.Thread(target=reflect_on_user, args=(self.memory,), daemon=True).start()

def main():
    app = FloatingAgentUI()
    app.root.mainloop()

if __name__ == "__main__":
    main()