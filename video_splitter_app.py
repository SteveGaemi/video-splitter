"""Video Splitter: a small window for splitting videos into size-limited parts."""

import os
import queue
import re
import sys
import threading
import traceback
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import movsplit

APP_VERSION = "1.0.1"
VIDEO_EXTS = (".mov", ".mp4", ".m4v")
LOG_FONT = ("Consolas", 10) if sys.platform == "win32" else ("Menlo", 11)
ALL_FILES = ("All files", "*.*" if sys.platform == "win32" else "*")


class App:
    def __init__(self, root):
        self.root = root
        root.title("Video Splitter %s" % APP_VERSION)
        root.minsize(620, 460)
        self.events = queue.Queue()
        self.worker = None
        self.out_dir_auto = True
        self.quiet = False  # selftest: no dialogs
        self.finished = False

        pad = {"padx": 8, "pady": 4}
        form = ttk.Frame(root, padding=12)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)

        ttk.Label(form, text="Video file or folder:").grid(row=0, column=0, sticky="w", **pad)
        self.input_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.input_var).grid(row=0, column=1, sticky="ew", **pad)
        buttons = ttk.Frame(form)
        buttons.grid(row=0, column=2, sticky="w")
        ttk.Button(buttons, text="File…", command=self.choose_file).pack(side="left")
        ttk.Button(buttons, text="Folder…", command=self.choose_folder).pack(side="left")

        ttk.Label(form, text="Maximum part size:").grid(row=1, column=0, sticky="w", **pad)
        size_row = ttk.Frame(form)
        size_row.grid(row=1, column=1, sticky="w", **pad)
        self.size_var = tk.StringVar(value="2")
        ttk.Entry(size_row, textvariable=self.size_var, width=8).pack(side="left")
        self.unit_var = tk.StringVar(value="GB")
        ttk.OptionMenu(size_row, self.unit_var, "GB", "GB", "MB").pack(side="left", padx=6)

        ttk.Label(form, text="Save parts to:").grid(row=2, column=0, sticky="w", **pad)
        self.out_var = tk.StringVar()
        out_entry = ttk.Entry(form, textvariable=self.out_var)
        out_entry.grid(row=2, column=1, sticky="ew", **pad)
        out_entry.bind("<Key>", lambda e: setattr(self, "out_dir_auto", False))
        ttk.Button(form, text="Choose…", command=self.choose_out).grid(row=2, column=2, sticky="w")

        self.verify_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(form, text="Check the parts against the original after splitting",
                        variable=self.verify_var).grid(row=3, column=1, sticky="w", **pad)

        actions = ttk.Frame(form)
        actions.grid(row=4, column=1, sticky="w", **pad)
        self.split_button = ttk.Button(actions, text="Split", command=self.start_split)
        self.split_button.pack(side="left")
        self.join_button = ttk.Button(actions, text="Rejoin Parts…", command=self.start_join)
        self.join_button.pack(side="left", padx=8)

        self.progress = ttk.Progressbar(root, maximum=1000)
        self.progress.pack(fill="x", padx=20)
        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(root, textvariable=self.status_var).pack(anchor="w", padx=20, pady=(4, 0))

        log_frame = ttk.Frame(root, padding=(12, 8, 12, 12))
        log_frame.pack(fill="both", expand=True)
        self.log_text = tk.Text(log_frame, height=14, wrap="word", state="disabled",
                                font=LOG_FONT)
        scroll = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)

        root.after(100, self.poll)

    # ---- choosing paths -------------------------------------------------

    def choose_file(self):
        path = filedialog.askopenfilename(
            title="Choose a video",
            filetypes=[("Videos", "*.mov *.MOV *.mp4 *.MP4 *.m4v"), ALL_FILES])
        if path:
            self.set_input(path)

    def choose_folder(self):
        path = filedialog.askdirectory(title="Choose a folder of videos")
        if path:
            self.set_input(path)

    def set_input(self, path):
        self.input_var.set(path)
        if self.out_dir_auto:
            folder = path if os.path.isdir(path) else os.path.dirname(path)
            self.out_var.set(os.path.join(folder, "split"))

    def choose_out(self):
        path = filedialog.askdirectory(title="Choose where to save the parts")
        if path:
            self.out_var.set(path)
            self.out_dir_auto = False

    # ---- running work ---------------------------------------------------

    def log(self, message):
        self.events.put(("log", message))

    def run_in_background(self, func):
        if self.worker and self.worker.is_alive():
            return
        self.split_button.state(["disabled"])
        self.join_button.state(["disabled"])
        self.progress["value"] = 0

        def target():
            try:
                func()
            except movsplit.SplitError as e:
                self.events.put(("error", str(e)))
            except Exception as e:  # show unexpected failures instead of dying silently
                self.log(traceback.format_exc())
                self.events.put(("error", "Unexpected error: %s" % e))
            finally:
                self.events.put(("done", None))

        self.worker = threading.Thread(target=target, daemon=True)
        self.worker.start()

    def ask_main_thread(self, question):
        answer = {}
        ready = threading.Event()
        self.events.put(("ask", (question, answer, ready)))
        ready.wait()
        return answer["yes"]

    def poll(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "log":
                    self.log_text.configure(state="normal")
                    self.log_text.insert("end", value + "\n")
                    self.log_text.see("end")
                    self.log_text.configure(state="disabled")
                elif kind == "progress":
                    self.progress["value"] = int(value * 1000)
                elif kind == "status":
                    self.status_var.set(value)
                elif kind == "ask":
                    question, answer, ready = value
                    answer["yes"] = self.quiet or messagebox.askyesno("Video Splitter", question)
                    ready.set()
                elif kind == "error":
                    self.status_var.set("Stopped with an error.")
                    self.log_text.configure(state="normal")
                    self.log_text.insert("end", "Error: %s\n" % value)
                    self.log_text.see("end")
                    self.log_text.configure(state="disabled")
                    if not self.quiet:
                        messagebox.showerror("Video Splitter", value)
                elif kind == "done":
                    self.finished = True
                    self.split_button.state(["!disabled"])
                    self.join_button.state(["!disabled"])
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    # ---- split ----------------------------------------------------------

    def warn(self, message):
        if self.quiet:
            self.log("Warning: %s" % message)
            self.events.put(("status", "Stopped: %s" % message))
            self.events.put(("done", None))
        else:
            messagebox.showwarning("Video Splitter", message)

    def start_split(self):
        source = self.input_var.get().strip()
        out_dir = self.out_var.get().strip()
        if not source or not os.path.exists(source):
            self.warn("Choose a video file or folder first.")
            return
        try:
            target = movsplit.parse_size(self.size_var.get() + self.unit_var.get())
        except movsplit.SplitError as e:
            self.warn(str(e))
            return
        if target <= 0:
            self.warn("The size must be larger than zero.")
            return
        if not out_dir:
            self.warn("Choose where to save the parts.")
            return
        if os.path.isdir(source):
            files = sorted(os.path.join(source, f) for f in os.listdir(source)
                           if f.lower().endswith(VIDEO_EXTS) and not f.startswith(".")
                           and not re.search(r"_part\d+\.[^.]+$", f))
            if not files:
                self.warn("No videos found in that folder.")
                return
        else:
            files = [source]
        verify = self.verify_var.get()
        label = "%s %s" % (self.size_var.get().strip(), self.unit_var.get())
        self.log("Maximum part size: %s (%s bytes)" % (label, format(target, ",")))
        self.run_in_background(lambda: self.split_all(files, target, out_dir, verify))

    def split_all(self, files, target, out_dir, verify):
        failed = []
        for i, path in enumerate(files):
            name = os.path.basename(path)
            self.events.put(("status", "Splitting %s (%d of %d)..." % (name, i + 1, len(files))))

            def progress(fraction, i=i):
                self.events.put(("progress", (i + fraction) / len(files)))

            def confirm(existing):
                names = "\n".join(os.path.basename(p) for p in existing[:6])
                more = "\n…" if len(existing) > 6 else ""
                return self.ask_main_thread(
                    "These files already exist in the output folder:\n\n%s%s\n\n"
                    "Replace them?" % (names, more))

            try:
                parts = movsplit.split_file(path, target, out_dir, log=self.log,
                                            progress=progress, confirm_overwrite=confirm)
                if parts and verify:
                    self.events.put(("status", "Checking %s..." % name))
                    self.log("Checking the parts against the original...")
                    if movsplit.verify_parts(path, parts[0], log=self.log):
                        self.log("OK: the parts rebuild %s exactly." % name)
                    else:
                        failed.append(name)
                        self.log("PROBLEM: the parts do not match %s." % name)
            except movsplit.SplitError as e:
                failed.append(name)
                self.log("Error with %s: %s" % (name, e))
            self.log("")
        self.events.put(("progress", 1.0))
        if failed:
            self.events.put(("status", "Finished with problems: %s" % ", ".join(failed)))
            self.events.put(("error", "Some files could not be split or checked:\n"
                             + "\n".join(failed)))
        else:
            self.events.put(("status", "Done."))

    # ---- join -----------------------------------------------------------

    def start_join(self):
        part = filedialog.askopenfilename(
            title="Choose any part of the split video",
            filetypes=[("Video parts", "*_part*.*"), ALL_FILES])
        if not part:
            return
        try:
            parts = movsplit.find_parts(part)
            manifest = movsplit.Movie(parts[0]).manifest
            if manifest is None:
                raise movsplit.SplitError("That file was not made by Video Splitter.")
        except movsplit.SplitError as e:
            messagebox.showerror("Video Splitter", str(e))
            return
        out = filedialog.asksaveasfilename(
            title="Save the rejoined video as",
            initialdir=os.path.dirname(part),
            initialfile="rejoined_" + manifest["source_name"])
        if not out:
            return
        if os.path.abspath(out) in (os.path.abspath(p) for p in parts):
            messagebox.showerror("Video Splitter", "Choose a name that is not one of the parts.")
            return

        def work():
            self.events.put(("status", "Rejoining %d parts..." % len(parts)))
            movsplit.join_parts(part, out, log=self.log,
                                progress=lambda f: self.events.put(("progress", f)))
            self.log("Saved %s" % out)
            self.events.put(("progress", 1.0))
            self.events.put(("status", "Done."))
        self.run_in_background(work)


def run_selftest(root, app, args):
    """--selftest [VIDEO SIZE OUTDIR]: open the window; with arguments, also split
    VIDEO through the window's own code path, check the parts and exit with 0 on
    success. Used to test the packaged apps."""
    result = {"code": 0}
    if len(args) != 3:
        root.after(500, root.destroy)
        return result
    video, size, out_dir = args
    app.quiet = True
    app.set_input(video)
    app.out_var.set(out_dir)
    app.size_var.set(size[:-2])  # e.g. "1.5MB" or "2GB"
    app.unit_var.set(size[-2:].upper())
    root.after(300, app.start_split)

    def wait():
        if not app.finished or not app.events.empty():
            root.after(200, wait)
            return
        log = app.log_text.get("1.0", "end")
        print(log)
        print("STATUS:", app.status_var.get())
        ok = app.status_var.get() == "Done." and "OK: the parts rebuild" in log
        result["code"] = 0 if ok else 1
        root.destroy()
    root.after(1000, wait)
    return result


def main():
    if sys.platform == "win32":
        try:  # sharp text on high-DPI Windows displays
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    app = App(root)
    result = None
    if "--selftest" in sys.argv:
        result = run_selftest(root, app, sys.argv[sys.argv.index("--selftest") + 1:])
    root.mainloop()
    if result:
        sys.exit(result["code"])


if __name__ == "__main__":
    main()
