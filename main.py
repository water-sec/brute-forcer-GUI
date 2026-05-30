#!/usr/bin/env python3
import tkinter as tk
from tkinter import ttk, scrolledtext, messagebox
import threading
import requests
import time
import queue
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ----- Parse raw HTTP request -----
def parse_raw_http(raw_text):
    lines = raw_text.splitlines()
    if not lines:
        raise ValueError("Empty request")
    request_line = lines[0].strip()
    parts = request_line.split()
    if len(parts) < 2:
        raise ValueError("Invalid request line")
    method = parts[0].upper()
    path = parts[1]
    http_version = parts[2] if len(parts) > 2 else "HTTP/1.1"
    headers = {}
    body = ""
    i = 1
    while i < len(lines):
        line = lines[i].rstrip('\r\n')
        if line == "":
            i += 1
            if i < len(lines):
                body = "\n".join(lines[i:])
            break
        if ':' in line:
            key, value = line.split(':', 1)
            headers[key.strip()] = value.strip()
        i += 1
    if 'Host' not in headers:
        headers['Host'] = 'localhost'
    return method, path, headers, body, http_version

# ----- Worker thread -----
class WorkerThread(threading.Thread):
    def __init__(self, task_queue, result_queue, stop_event, use_https, timeout,
                 match_string, case_sensitive):
        super().__init__(daemon=True)
        self.task_queue = task_queue
        self.result_queue = result_queue
        self.stop_event = stop_event
        self.use_https = use_https
        self.timeout = timeout
        self.match_string = match_string
        self.case_sensitive = case_sensitive

    def run(self):
        session = requests.Session()
        session.verify = False
        session.headers.update({'Connection': 'keep-alive'})
        try:
            while not self.stop_event.is_set():
                try:
                    pos, char, raw_text = self.task_queue.get(timeout=0.2)
                except queue.Empty:
                    continue
                if self.stop_event.is_set():
                    break
                try:
                    method, path, headers, body, _ = parse_raw_http(raw_text)
                    if body:
                        headers['Content-Length'] = str(len(body.encode('utf-8')))
                    host = headers.get('Host', 'localhost')
                    scheme = 'https' if self.use_https else 'http'
                    url = f"{scheme}://{host}{path}"

                    start_time = time.time()
                    resp = session.request(
                        method, url,
                        headers=headers,
                        data=body if body else None,
                        timeout=self.timeout,
                        allow_redirects=False
                    )
                    elapsed = time.time() - start_time
                    status_code = resp.status_code
                    length = len(resp.content)
                    error = ""
                    timed_out = False

                    matched = False
                    if self.match_string:
                        text = resp.text
                        search_in = text if self.case_sensitive else text.lower()
                        match_val = self.match_string if self.case_sensitive else self.match_string.lower()
                        if match_val in search_in:
                            matched = True
                except requests.exceptions.Timeout:
                    status_code = "Timeout"
                    length = 0
                    error = "Timeout"
                    timed_out = True
                    matched = False
                except Exception as e:
                    status_code = "Error"
                    length = 0
                    error = str(e)
                    timed_out = False
                    matched = False

                self.result_queue.put((pos, char, status_code, length, timed_out, error, raw_text, matched))
                self.task_queue.task_done()
        finally:
            session.close()

# ----- Brute Force Controller -----
class BruteForceController(threading.Thread):
    def __init__(self, raw_template, max_pos, charset, num_threads, use_https, timeout,
                 update_cb, stop_event, finished_cb, match_string, case_sensitive):
        super().__init__(daemon=True)
        self.raw_template = raw_template
        self.max_pos = max_pos
        self.charset = charset
        self.num_threads = num_threads
        self.use_https = use_https
        self.timeout = timeout
        self.update_cb = update_cb
        self.stop_event = stop_event
        self.finished_cb = finished_cb
        self.match_string = match_string
        self.case_sensitive = case_sensitive

    def run(self):
        task_queue = queue.Queue()
        result_queue = queue.Queue()
        workers = []

        for _ in range(self.num_threads):
            w = WorkerThread(task_queue, result_queue, self.stop_event,
                             self.use_https, self.timeout,
                             self.match_string, self.case_sensitive)
            w.start()
            workers.append(w)

        total_tasks = 0
        try:
            for pos in range(1, self.max_pos + 1):
                if self.stop_event.is_set():
                    break
                for char in self.charset:
                    if self.stop_event.is_set():
                        break
                    raw_text = self.raw_template.replace('$pos$', str(pos)).replace('$char$', char)
                    task_queue.put((pos, char, raw_text))
                    total_tasks += 1

            processed = 0
            while processed < total_tasks and not self.stop_event.is_set():
                try:
                    result = result_queue.get(timeout=0.5)
                    pos, char, status_code, length, timed_out, error, raw_text, matched = result
                    self.update_cb(pos, char, status_code, length, timed_out, error, raw_text, matched)
                    processed += 1
                except queue.Empty:
                    continue

            if self.stop_event.is_set():
                while not result_queue.empty():
                    try:
                        result = result_queue.get_nowait()
                        pos, char, status_code, length, timed_out, error, raw_text, matched = result
                        self.update_cb(pos, char, status_code, length, timed_out, error, raw_text, matched)
                    except queue.Empty:
                        break
        finally:
            self.stop_event.set()
            for w in workers:
                w.join(timeout=1)
            if self.finished_cb:
                self.finished_cb()

# ----- GUI Application -----
class BruteForcerApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Brute Forcer - $pos$ & $char$")
        self.root.geometry("1090x570")

        self.stop_event = threading.Event()
        self.controller_thread = None
        self.results = []
        self.current_status_filter = "All"
        self.current_length_filter = "All"
        self.attack_running = False

        self.create_widgets()

    def create_widgets(self):
        top_frame = ttk.LabelFrame(self.root, text="Settings", padding=5)
        top_frame.pack(fill=tk.X, padx=5, pady=2)

        row0 = 0
        ttk.Label(top_frame, text="Raw Request ($pos$, $char$):").grid(row=row0, column=0, sticky=tk.W, columnspan=2)
        btn_frame = ttk.Frame(top_frame)
        btn_frame.grid(row=row0, column=2, sticky=tk.W, padx=5)
        self.insert_pos_btn = ttk.Button(btn_frame, text="Insert $pos$", width=12,
                                         command=lambda: self.insert_placeholder("$pos$"))
        self.insert_pos_btn.pack(side=tk.LEFT, padx=2)
        self.insert_char_btn = ttk.Button(btn_frame, text="Insert $char$", width=12,
                                          command=lambda: self.insert_placeholder("$char$"))
        self.insert_char_btn.pack(side=tk.LEFT, padx=2)

        self.guide_btn = ttk.Button(btn_frame, text="?", width=3, command=self.show_usage_guide)
        self.guide_btn.pack(side=tk.LEFT, padx=5)

        self.request_text = scrolledtext.ScrolledText(top_frame, width=80, height=6, font=('Courier New', 10))
        self.request_text.grid(row=1, column=0, columnspan=8, sticky=tk.EW, pady=2)
        self._placeholder = ("POST /login HTTP/1.1\n"
                             "Host: example.com\n"
                             "Content-Type: application/x-www-form-urlencoded\n\n"
                             "user=admin&pos=$pos$&char=$char$")
        self._placeholder_active = True
        self.request_text.insert(tk.END, self._placeholder)
        self.request_text.config(foreground='grey')
        self.request_text.bind('<FocusIn>', self._clear_placeholder)
        self.request_text.bind('<FocusOut>', self._add_placeholder)
        self.request_text.bind('<Key>', self._on_key_press)

        row2 = 2
        self.https_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(top_frame, text="HTTPS", variable=self.https_var).grid(row=row2, column=0, sticky=tk.W, pady=3)

        ttk.Label(top_frame, text="Max pos:").grid(row=row2, column=1, sticky=tk.E, padx=2)
        self.max_pos = tk.IntVar(value=20)
        ttk.Spinbox(top_frame, from_=1, to=100, textvariable=self.max_pos, width=4).grid(row=row2, column=2, sticky=tk.W)

        ttk.Label(top_frame, text="Charset:").grid(row=row2, column=3, sticky=tk.E, padx=2)
        # --- الخيارات النهائية ---
        self.char_set_combo = ttk.Combobox(top_frame, values=[
            "Digits + Lowercase",              # 1: أرقام + حروف صغيرة
            "Digits + Lower + Upper",          # 2: أرقام + حروف كبيرة وصغيرة
            "Digits + Lower+Upper + Symbols",  # 3: أرقام + حروف كبيرة وصغيرة + رموز
            "Custom"                           # 4: مخصص
        ], state="readonly", width=26)
        self.char_set_combo.current(1)   # الافتراضي الثاني
        self.char_set_combo.grid(row=row2, column=4, sticky=tk.W)
        self.char_set_combo.bind('<<ComboboxSelected>>', self.on_charset_change)

        self.custom_entry = ttk.Entry(top_frame, width=18, state='disabled')
        self.custom_entry.grid(row=row2, column=5, sticky=tk.W, padx=2)

        row3 = 3
        ttk.Label(top_frame, text="Speed:").grid(row=row3, column=0, sticky=tk.E, padx=2)
        self.speed_combo = ttk.Combobox(top_frame, values=["Fast", "Normal", "Slow", "Very Slow"],
                                       state="readonly", width=8)
        self.speed_combo.current(1)
        self.speed_combo.grid(row=row3, column=1, sticky=tk.W)

        ttk.Label(top_frame, text="Timeout:").grid(row=row3, column=2, sticky=tk.E, padx=2)
        self.timeout_var = tk.DoubleVar(value=10.0)
        ttk.Spinbox(top_frame, from_=1, to=60, textvariable=self.timeout_var, width=4).grid(row=row3, column=3, sticky=tk.W)

        ttk.Label(top_frame, text="Threads:").grid(row=row3, column=4, sticky=tk.E, padx=2)
        self.thread_count_var = tk.IntVar(value=5)
        self.thread_spinbox = ttk.Spinbox(top_frame, from_=1, to=50, textvariable=self.thread_count_var, width=4, command=self._check_thread_warning)
        self.thread_spinbox.grid(row=row3, column=5, sticky=tk.W)
        self.thread_warning_label = ttk.Label(top_frame, text="", foreground="red")
        self.thread_warning_label.grid(row=row3, column=6, sticky=tk.W, padx=5)

        row4 = 4
        ttk.Label(top_frame, text="Match:").grid(row=row4, column=0, sticky=tk.E, padx=2)
        self.match_string_var = tk.StringVar()
        self.match_entry = ttk.Entry(top_frame, textvariable=self.match_string_var, width=20)
        self.match_entry.grid(row=row4, column=1, columnspan=2, sticky=tk.W)
        self.case_sensitive_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(top_frame, text="Case Sensitive", variable=self.case_sensitive_var).grid(row=row4, column=3, sticky=tk.W, padx=5)

        row5 = 5
        self.start_btn = ttk.Button(top_frame, text="Start", command=self.toggle_attack)
        self.start_btn.grid(row=row5, column=0, sticky=tk.W, pady=5)

        self.copy_btn = ttk.Button(top_frame, text="Copy Results", command=self.copy_results)
        self.copy_btn.grid(row=row5, column=1, sticky=tk.W, padx=10)

        row6 = 6
        self.progress_var = tk.StringVar(value="Ready")
        ttk.Label(top_frame, textvariable=self.progress_var).grid(row=row6, column=0, columnspan=8, sticky=tk.W)

        # Results frame
        result_frame = ttk.LabelFrame(self.root, text="Results", padding=5)
        result_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=2)

        filter_frame = ttk.Frame(result_frame)
        filter_frame.pack(fill=tk.X, pady=2)
        ttk.Label(filter_frame, text="Status filter:").pack(side=tk.LEFT)
        self.status_filter_combo = ttk.Combobox(filter_frame, values=["All"], state="readonly", width=8)
        self.status_filter_combo.pack(side=tk.LEFT, padx=5)
        self.status_filter_combo.bind('<<ComboboxSelected>>', self.apply_filters)
        ttk.Label(filter_frame, text="Length filter:").pack(side=tk.LEFT, padx=10)
        self.length_filter_combo = ttk.Combobox(filter_frame, values=["All"], state="readonly", width=8)
        self.length_filter_combo.pack(side=tk.LEFT, padx=5)
        self.length_filter_combo.bind('<<ComboboxSelected>>', self.apply_filters)

        columns = ("#", "Pos", "Char", "Status", "Length", "Timeout", "Matched", "Error", "raw")
        self.tree = ttk.Treeview(result_frame, columns=columns, show="headings", selectmode="browse", height=10)
        self.tree.heading("#", text="#")
        self.tree.heading("Pos", text="Pos")
        self.tree.heading("Char", text="Char")
        self.tree.heading("Status", text="Status")
        self.tree.heading("Length", text="Length")
        self.tree.heading("Timeout", text="Timeout")
        self.tree.heading("Matched", text="Matched")
        self.tree.heading("Error", text="Error")
        self.tree.heading("raw", text="Raw")

        self.tree.column("#", width=30, anchor='center')
        self.tree.column("Pos", width=40, anchor='center')
        self.tree.column("Char", width=40, anchor='center')
        self.tree.column("Status", width=50, anchor='center')
        self.tree.column("Length", width=50, anchor='center')
        self.tree.column("Timeout", width=50, anchor='center')
        self.tree.column("Matched", width=60, anchor='center')
        self.tree.column("Error", width=150, anchor='w')
        self.tree.column("raw", width=0, stretch=False)

        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar = ttk.Scrollbar(result_frame, orient=tk.VERTICAL, command=self.tree.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.configure(yscrollcommand=scrollbar.set)

        self.tree.bind('<<TreeviewSelect>>', self.on_row_select)
        self.tree.bind('<ButtonRelease-1>', self.on_cell_click)

        concat_frame = ttk.LabelFrame(self.root, text="Assembled Result", padding=5)
        concat_frame.pack(fill=tk.X, padx=5, pady=2)
        self.concat_var = tk.StringVar()
        self.concat_entry = ttk.Entry(concat_frame, textvariable=self.concat_var, state='readonly', font=('Courier New', 11))
        self.concat_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
        self.copy_concat_btn = ttk.Button(concat_frame, text="Copy Result", command=self.copy_concat)
        self.copy_concat_btn.pack(side=tk.RIGHT, padx=5)

        req_display_frame = ttk.LabelFrame(self.root, text="Sent Request", padding=5)
        req_display_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=2)
        self.req_display = scrolledtext.ScrolledText(req_display_frame, height=5, font=('Courier New', 10))
        self.req_display.pack(fill=tk.BOTH, expand=True)

    # ----- Usage guide -----
    def show_usage_guide(self):
        guide_text = (
            "Usage Guide for $pos$ and $char$:\n\n"
            "$pos$  – position number (1 to Max pos).\n"
            "        Example: password[$pos$] → password[1], password[2]...\n\n"
            "$char$ – character being tested at that position.\n"
            "        Example: &char=$char$ → &char=a, &char=b...\n\n"
            "Insert these markers anywhere in the raw request.\n"
            "The tool sends a request for every combination of pos and char.\n\n"
            "Charset options:\n"
            "  Digits + Lowercase: 0-9 a-z\n"
            "  Digits + Lower + Upper: 0-9 a-z A-Z\n"
            "  Digits + Lower+Upper + Symbols: 0-9 a-z A-Z !@#$...\n"
            "  Custom: define your own characters."
        )
        messagebox.showinfo("Usage Guide", guide_text)

    # ----- Placeholder management -----
    def _clear_placeholder(self, event=None):
        if self._placeholder_active:
            self.request_text.delete('1.0', tk.END)
            self.request_text.config(foreground='black')
            self._placeholder_active = False

    def _add_placeholder(self, event=None):
        if not self.request_text.get('1.0', 'end-1c').strip() and not self._placeholder_active:
            self.request_text.insert(tk.END, self._placeholder)
            self.request_text.config(foreground='grey')
            self._placeholder_active = True

    def _on_key_press(self, event):
        if self._placeholder_active:
            self.request_text.delete('1.0', tk.END)
            self.request_text.config(foreground='black')
            self._placeholder_active = False

    def insert_placeholder(self, placeholder):
        self._clear_placeholder()
        try:
            selected = self.request_text.get(tk.SEL_FIRST, tk.SEL_LAST)
            self.request_text.delete(tk.SEL_FIRST, tk.SEL_LAST)
            self.request_text.insert(tk.INSERT, placeholder)
        except tk.TclError:
            self.request_text.insert(tk.INSERT, placeholder)

    def _check_thread_warning(self):
        try:
            count = self.thread_count_var.get()
        except:
            return
        if count > 5:
            self.thread_warning_label.config(text="⚠ High thread count may crash!")
        else:
            self.thread_warning_label.config(text="")

    # ----- Updated get_charset() -----
    def get_charset(self):
        selection = self.char_set_combo.get()
        if selection == "Digits + Lowercase":
            import string
            return string.digits + string.ascii_lowercase
        elif selection == "Digits + Lower + Upper":
            import string
            return string.digits + string.ascii_lowercase + string.ascii_uppercase
        elif selection == "Digits + Lower+Upper + Symbols":
            import string
            return string.digits + string.ascii_lowercase + string.ascii_uppercase + "!@#$%^&*()_+-=[]{}|;:,.<>?/"
        elif selection == "Custom":
            return self.custom_entry.get()
        return ""

    def on_charset_change(self, event=None):
        if self.char_set_combo.get() == "Custom":
            self.custom_entry.config(state='normal')
        else:
            self.custom_entry.config(state='disabled')

    def get_speed_delay(self):
        mapping = {
            "Fast": 0.0,
            "Normal": 0.1,
            "Slow": 0.5,
            "Very Slow": 2.0
        }
        return mapping.get(self.speed_combo.get(), 0.1)

    # ----- Toggle attack -----
    def toggle_attack(self):
        if self.attack_running:
            self.stop_event.set()
            self.start_btn.config(text="Stopping...", state=tk.DISABLED)
            self.progress_var.set("Stopping...")
        else:
            raw = self.request_text.get("1.0", tk.END).strip()
            if self._placeholder_active:
                raw = ""
            if not raw:
                messagebox.showerror("Error", "Enter a raw request first")
                return
            if '$pos$' not in raw or '$char$' not in raw:
                messagebox.showerror("Error", "Request must contain $pos$ and $char$")
                return

            charset = self.get_charset()
            if not charset:
                messagebox.showerror("Error", "Charset is empty")
                return

            for item in self.tree.get_children():
                self.tree.delete(item)
            self.results.clear()
            self.status_filter_combo['values'] = ["All"]
            self.status_filter_combo.set("All")
            self.current_status_filter = "All"
            self.length_filter_combo['values'] = ["All"]
            self.length_filter_combo.set("All")
            self.current_length_filter = "All"
            self.concat_var.set("")

            self.stop_event.clear()
            use_https = self.https_var.get()
            timeout = self.timeout_var.get()
            num_threads = self.thread_count_var.get()
            match_string = self.match_string_var.get().strip()
            case_sensitive = self.case_sensitive_var.get()

            self.attack_running = True
            self.start_btn.config(text="Stop", state=tk.NORMAL)
            self.progress_var.set("Attacking...")

            def on_finished():
                self.attack_running = False
                self.root.after(0, self._attack_finished_ui)

            self.controller_thread = BruteForceController(
                raw, self.max_pos.get(), charset, num_threads,
                use_https, timeout,
                self.update_result, self.stop_event,
                finished_cb=on_finished,
                match_string=match_string,
                case_sensitive=case_sensitive
            )
            self.controller_thread.start()

    def _attack_finished_ui(self):
        self.start_btn.config(text="Start", state=tk.NORMAL)
        self.progress_var.set("Stopped" if self.stop_event.is_set() else "Finished")

    def update_result(self, pos, char, status_code, length, timed_out, error, raw_text, matched):
        record = {
            "pos": pos,
            "char": char,
            "status": str(status_code),
            "length": length,
            "timeout": "Yes" if timed_out else "No",
            "matched": "Yes" if matched else "No",
            "error": error,
            "raw": raw_text
        }
        self.results.append(record)
        self.root.after(0, self._add_to_tree, record)

    def _add_to_tree(self, record):
        status_ok = (self.current_status_filter == "All" or self.current_status_filter == record["status"])
        length_ok = (self.current_length_filter == "All" or self.current_length_filter == str(record["length"]))
        if status_ok and length_ok:
            idx = len(self.tree.get_children()) + 1
            self.tree.insert("", tk.END, iid=str(idx),
                             values=(idx, record["pos"], record["char"],
                                     record["status"], record["length"],
                                     record["timeout"], record["matched"],
                                     record["error"], record["raw"]))
        statuses = sorted(set(r["status"] for r in self.results), key=str)
        self.status_filter_combo['values'] = ["All"] + statuses
        lengths = sorted(set(str(r["length"]) for r in self.results), key=lambda x: int(x))
        self.length_filter_combo['values'] = ["All"] + lengths
        self.progress_var.set(f"Done {len(self.results)} attempts")
        self.update_assembled_result()

    def apply_filters(self, event=None):
        self.current_status_filter = self.status_filter_combo.get()
        self.current_length_filter = self.length_filter_combo.get()
        for item in self.tree.get_children():
            self.tree.delete(item)
        filtered = [r for r in self.results if
                    (self.current_status_filter == "All" or r["status"] == self.current_status_filter) and
                    (self.current_length_filter == "All" or str(r["length"]) == self.current_length_filter)]
        for i, rec in enumerate(filtered, 1):
            self.tree.insert("", tk.END, iid=str(i),
                             values=(i, rec["pos"], rec["char"], rec["status"],
                                     rec["length"], rec["timeout"], rec["matched"],
                                     rec["error"], rec["raw"]))
        self.update_assembled_result()

    def on_cell_click(self, event):
        region = self.tree.identify_region(event.x, event.y)
        if region != "cell":
            return
        column = self.tree.identify_column(event.x)
        item = self.tree.identify_row(event.y)
        if not item:
            return
        vals = self.tree.item(item, 'values')
        if not vals:
            return
        if column == "#4":
            status_val = vals[3]
            self.status_filter_combo.set(status_val)
            self.apply_filters()
        elif column == "#5":
            length_val = vals[4]
            self.length_filter_combo.set(str(length_val))
            self.apply_filters()

    def on_row_select(self, event):
        selected = self.tree.focus()
        if not selected:
            return
        values = self.tree.item(selected, 'values')
        if values and len(values) >= 9:
            raw = values[8]
            self.req_display.delete("1.0", tk.END)
            self.req_display.insert(tk.END, raw)

    def update_assembled_result(self):
        filtered = [r for r in self.results if
                    (self.current_status_filter == "All" or r["status"] == self.current_status_filter) and
                    (self.current_length_filter == "All" or str(r["length"]) == self.current_length_filter)]
        if self.match_string_var.get().strip():
            filtered = [r for r in filtered if r["matched"] == "Yes"]
        if not filtered:
            self.concat_var.set("")
            return
        filtered.sort(key=lambda r: r["pos"])
        grouped_by_pos = {}
        for r in filtered:
            grouped_by_pos.setdefault(r["pos"], []).append(r)
        pos_dict = {}
        for pos, records in grouped_by_pos.items():
            if not records:
                continue
            if len(records) == 1:
                pos_dict[pos] = records[0]["char"]
                continue
            length_counts = {}
            for r in records:
                length_counts[r["length"]] = length_counts.get(r["length"], 0) + 1
            best_record = min(records, key=lambda r: length_counts[r["length"]])
            pos_dict[pos] = best_record["char"]
        max_p = max(pos_dict.keys()) if pos_dict else 0
        chars = [pos_dict.get(p, "") for p in range(1, max_p + 1)]
        self.concat_var.set("".join(chars))

    def copy_concat(self):
        result = self.concat_var.get()
        if result:
            self.root.clipboard_clear()
            self.root.clipboard_append(result)
            messagebox.showinfo("Copied", "Result copied to clipboard")
        else:
            messagebox.showinfo("Info", "No result to copy")

    def copy_results(self):
        if not self.results:
            messagebox.showinfo("Info", "No results to copy")
            return
        import csv, io
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["#", "Pos", "Char", "Status", "Length", "Timeout", "Matched", "Error", "Comment"])
        for i, r in enumerate(self.results, 1):
            writer.writerow([i, r["pos"], r["char"], r["status"], r["length"], r["timeout"], r["matched"], r["error"], ""])
        self.root.clipboard_clear()
        self.root.clipboard_append(output.getvalue())
        messagebox.showinfo("Done", "Results copied to clipboard")

if __name__ == "__main__":
    root = tk.Tk()
    app = BruteForcerApp(root)
    root.mainloop()
