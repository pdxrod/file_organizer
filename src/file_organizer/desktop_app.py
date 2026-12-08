#!/usr/bin/env python3
"""Desktop GUI wrapper for file_organizer using Tkinter."""

import sys, os, shutil, threading, subprocess, signal, time
from pathlib import Path

# Add src/ to path so we can import the package
sys.path.insert(0, str(Path(__file__).parent.parent))

# config.yaml lives at the project root (next to organize)
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

try:
    from file_organizer.config import resolve_log_path
except ImportError:
    resolve_log_path = None

try:
    import tkinter as tk
    from tkinter import ttk, scrolledtext, messagebox, filedialog
except ImportError:
    print("Tkinter not available — GUI requires Python with tkinter support.")
    print("Install: brew install python-tk@3.x (macOS) or apt install python3-tk (Linux)")
    sys.exit(1)


class _ToolTip:
    """A small pop-up that describes a widget while the mouse rests on
    it. Tk has no built-in tooltip, so this is a borderless Toplevel
    shown on <Enter> and destroyed on <Leave>/click."""

    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.tip = None
        widget.bind("<Enter>", self._show)
        widget.bind("<Leave>", self._hide)
        widget.bind("<ButtonPress>", self._hide)

    def _show(self, _event=None):
        if self.tip is not None:
            return
        x = self.widget.winfo_rootx() + 16
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 8
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry(f"+{x}+{y}")
        label = tk.Label(
            self.tip, text=self.text, justify=tk.LEFT,
            background="#ffffe0", relief=tk.SOLID, borderwidth=1,
            wraplength=380, padx=8, pady=5, font=("TkDefaultFont", 11),
        )
        label.pack()

    def _hide(self, _event=None):
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None

# Apple's bundled /usr/bin/python3 ships Tk 8.5 (2010-era Aqua Tk), which
# draws an empty black window and burns CPU on modern macOS. If this
# process was launched directly with such an interpreter, re-launch under
# a newer python3 (Tk 8.6+). './organize gui' already picks one; this
# heals direct runs like 'python3 desktop_app.py'.
if tk.TkVersion < 8.6 and sys.platform == "darwin":
    _relaunch = None
    for _name in ("python3.14", "python3.13", "python3.12",
                  "python3.11", "python3.10"):
        _exe = shutil.which(_name)
        if not _exe or _exe == sys.executable:
            continue
        try:
            _proc = subprocess.run(
                [_exe, "-c",
                 "import tkinter,sys;sys.exit(0 if tkinter.TkVersion>=8.6 else 1)"],
                capture_output=True, timeout=20,
            )
        except Exception:
            continue
        if _proc.returncode == 0:
            _relaunch = _exe
            break
    if _relaunch:
        # flush=True: os.execv discards buffered stdout, so the message
        # must be written before the exec replaces this process.
        print(f"(re-launching with {_relaunch} — this python3's Tk "
              f"{tk.TkVersion} draws a black window on modern macOS)",
              flush=True)
        os.execv(_relaunch,
                 [_relaunch, str(Path(__file__).resolve())] + sys.argv[1:])
    print(
        "This python3's Tk is too old for the GUI (it draws an empty\n"
        "black window on modern macOS) and no python3 with Tk 8.6+\n"
        "was found.\n"
        "\n"
        "Fix it with Homebrew, then run './organize gui' again:\n"
        "  brew install python-tk@3.14\n"
    )
    sys.exit(1)


class OrganizerGUI:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("File Organizer v2")
        self.root.geometry("800x600")
        self._running = False
        self._daemon_thread = None
        self._build_ui()

    def _build_ui(self):
        # Menu bar
        menubar = tk.Menu(self.root)
        self.root.config(menu=menubar)

        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Load Config...", command=self._load_config)
        file_menu.add_command(label="Edit Config", command=self._edit_config)
        file_menu.add_separator()
        file_menu.add_command(label="Quit", command=self.root.quit)
        menubar.add_cascade(label="File", menu=file_menu)

        actions_menu = tk.Menu(menubar, tearoff=0)
        actions_menu.add_command(label="Test Run (Dry Run)", command=self._test_run)
        actions_menu.add_command(label="Run Full Cycle", command=self._full_cycle)
        actions_menu.add_command(label="Sync Only", command=self._sync_only)
        actions_menu.add_separator()
        actions_menu.add_command(label="Start Daemon", command=self._start_daemon)
        actions_menu.add_command(label="Stop Daemon", command=self._stop_daemon)
        menubar.add_cascade(label="Actions", menu=actions_menu)

        # Main frame
        main = ttk.Frame(self.root, padding=10)
        main.pack(fill=tk.BOTH, expand=True)

        # Status bar
        self.status_var = tk.StringVar(value="Ready.")
        status = ttk.Label(self.root, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W)
        status.pack(side=tk.BOTTOM, fill=tk.X)

        # Config info
        config_frame = ttk.LabelFrame(main, text="Configuration", padding=5)
        config_frame.pack(fill=tk.X, pady=(0, 10))

        self.config_label = ttk.Label(config_frame, text="No config loaded.")
        self.config_label.pack(anchor=tk.W)

        # Control buttons
        btn_frame = ttk.Frame(main)
        btn_frame.pack(fill=tk.X, pady=5)

        def _button(text, command, tip, side=tk.LEFT):
            b = ttk.Button(btn_frame, text=text, command=command)
            b.pack(side=side, padx=2)
            _ToolTip(b, tip)
            return b

        _button(
            "Test Run", self._test_run,
            "One safe test run: shows what would happen without "
            "changing anything.",
        )
        _button(
            "Full Cycle", self._full_cycle,
            "One full run: scans your folders, builds the organized/ "
            "links, syncs your drive pairs, runs auto-git and dedup — "
            "the same as './organize auto'.",
        )
        _button(
            "Sync Only", self._sync_only,
            "Sync only: copies your folder pairs to Proton Drive and "
            "other drives. Nothing else runs.",
        )
        _button(
            "Start", self._start_daemon,
            "Start: runs organize in the background on a schedule, "
            "over and over.",
        )
        _button(
            "Stop", self._stop_daemon,
            "Stop: stops the background program.",
        )
        _button(
            "Exit", self._exit_app,
            "Exit: closes this window. The background program keeps "
            "running if you started it.",
            side=tk.RIGHT,
        )

        # Log output
        log_frame = ttk.LabelFrame(main, text="Log", padding=5)
        log_frame.pack(fill=tk.BOTH, expand=True)

        self.log_text = scrolledtext.ScrolledText(log_frame, height=20, wrap=tk.WORD)
        self.log_text.pack(fill=tk.BOTH, expand=True)

        # Try to load default config, then start the log auto-refresh.
        # _log_offset tracks how much of the log file the panel has
        # already shown, so refreshes append only new lines.
        self._log_offset = 0
        self._auto_load_config()
        self._refresh_log()

    def _default_config(self):
        """config.yaml lives at the project root (next to organize)."""
        candidates = [PROJECT_ROOT / "config.yaml", Path.cwd() / "config.yaml"]
        return next((p for p in candidates if p.exists()), PROJECT_ROOT / "config.yaml")

    def _auto_load_config(self):
        config_path = self._default_config()
        if config_path.exists():
            self.config_label.config(text=f"Config: {config_path.resolve()}")
        else:
            self.config_label.config(text="No config.yaml found — File > Load Config")

    def _load_config(self):
        path = filedialog.askopenfilename(
            title="Select config.yaml",
            filetypes=[("YAML files", "*.yaml *.yml"), ("All files", "*.*")]
        )
        if path:
            self.config_label.config(text=f"Config: {path}")

    def _edit_config(self):
        config_path = self._default_config()
        if not config_path.exists():
            messagebox.showwarning("No Config", "No config.yaml found. Create one first.")
            return
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(config_path)])
        elif sys.platform == "win32":
            os.startfile(str(config_path))
        else:
            subprocess.Popen(["xdg-open", str(config_path)])

    def _log(self, message):
        # _refresh_log leaves the widget DISABLED (read-only); enable it
        # around the insert or the write silently raises. Stick to the
        # bottom only when the user is already there, so scrolling up to
        # read older entries isn't yanked back down on every append.
        stick = self.log_text.yview()[1] >= 0.99
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, message + "\n")
        if stick:
            self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)
        self.root.update_idletasks()

    def _refresh_log(self):
        """Auto-refresh the log viewer every 3 seconds.

        Appends only the bytes written since the last refresh (the log
        only ever grows), like 'organize log' follows the file — the
        panel keeps scrolling with new entries instead of being redrawn
        from scratch, which used to freeze it at a stale snapshot and
        throw away the scroll position.
        """
        try:
            log_path = resolve_log_path() if resolve_log_path else str(
                PROJECT_ROOT / ".file_organizer.log")
            if os.path.exists(log_path):
                with open(log_path, 'r') as f:
                    f.seek(0, 2)
                    size = f.tell()
                    if size < self._log_offset:
                        # Log was truncated or rotated: restart from the
                        # end and redraw the panel once.
                        self._log_offset = 0
                        self.log_text.configure(state=tk.NORMAL)
                        self.log_text.delete(1.0, tk.END)
                        self.log_text.configure(state=tk.DISABLED)
                    f.seek(self._log_offset)
                    chunk = f.read()
                    self._log_offset = f.tell()
                if chunk:
                    self._log(chunk.rstrip("\n"))
                    # Keep the panel bounded: drop the oldest lines when
                    # it grows past the cap.
                    line_count = int(
                        self.log_text.index('end-1c').split('.')[0])
                    if line_count > 2000:
                        self.log_text.configure(state=tk.NORMAL)
                        self.log_text.delete(1.0, "500.0")
                        self.log_text.configure(state=tk.DISABLED)
        except Exception:
            pass
        self.root.after(3000, self._refresh_log)

    def _run_command(self, args):
        self._log(f"Running: python -m file_organizer {' '.join(args)}")
        self._running = True
        self.status_var.set("Running...")

        def target():
            try:
                proc = subprocess.Popen(
                    [sys.executable, "-m", "file_organizer"] + args,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    cwd=str(Path(__file__).parent.parent),
                    text=True, bufsize=1
                )
                for line in proc.stdout:
                    self.root.after(0, lambda l=line: self._log(l.rstrip()))
                proc.wait()
                self.root.after(0, lambda: self.status_var.set("Done."))
            except Exception as e:
                self.root.after(0, lambda: self._log(f"Error: {e}"))
                self.root.after(0, lambda: self.status_var.set("Error."))
            finally:
                self._running = False

        t = threading.Thread(target=target, daemon=True)
        t.start()

    def _test_run(self):
        self._run_command(["--scan-once"])

    def _full_cycle(self):
        if not messagebox.askyesno("Confirm", "Run FULL CYCLE? This changes your real files."):
            return
        self._run_command(["--REAL", "--scan-once"])

    def _sync_only(self):
        if not messagebox.askyesno("Confirm", "Run SYNC ONLY? This changes your real files."):
            return
        self._run_command(["--REAL", "--sync-only"])

    def _pid_file(self):
        try:
            from file_organizer.config import Config
            cfg = Config(str(PROJECT_ROOT / "config.yaml"))
            return str(cfg.data.get("pid_path") or "/tmp/file_organizer.pid")
        except Exception:
            return "/tmp/file_organizer.pid"

    def _daemon_pid(self):
        try:
            from file_organizer.single_instance import read_holder
            return read_holder(self._pid_file())
        except Exception:
            return 0

    def _kill_pid(self, pid, killed):
        """SIGTERM a pid, wait up to 5s, then SIGKILL. Returns True when
        the pid existed."""
        try:
            from file_organizer.single_instance import pid_alive
        except ImportError:
            pid_alive = lambda p: True  # noqa: E731
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return False
        self._log("Asked it to stop.")
        deadline = time.time() + 5
        while time.time() < deadline:
            if not pid_alive(pid):
                self._log("Stopped.")
                killed.append(pid)
                return True
            time.sleep(0.25)
        try:
            os.kill(pid, signal.SIGKILL)
            self._log("Had to force-stop it.")
        except OSError:
            pass
        killed.append(pid)
        return True

    def _start_daemon(self):
        holder = self._daemon_pid()
        if holder:
            self._log("File organizer is already running.")
            self._log("Only one organizer may run at a time — Stop it "
                      "here (or './organize stop') before starting another.")
            self.status_var.set("Already running.")
            return
        if not messagebox.askyesno("Confirm", "Start the background program? It runs continuously."):
            return
        self._run_command(["--REAL"])

    def _exit_app(self):
        """Stop the daemon (if any) and exit."""
        self._stop_daemon()
        self.root.destroy()

    def _stop_daemon(self):
        self._log("Stopping the program...")
        self.status_var.set("Stopping...")
        killed = []
        holder = self._daemon_pid()
        if holder:
            self._kill_pid(holder, killed)
        # Fallback for daemons started by older versions that never
        # wrote the pid file: any other file_organizer process we can
        # see — never this GUI itself.
        try:
            result = subprocess.run(
                ["pgrep", "-f", "file_organizer"],
                capture_output=True, text=True
            )
            for pid_s in result.stdout.split():
                try:
                    pid = int(pid_s.strip())
                except ValueError:
                    continue
                if pid == os.getpid() or pid in killed:
                    continue
                self._kill_pid(pid, killed)
        except Exception as e:
            self._log(f"Error checking for running programs: {e}")
        self._running = False
        if killed:
            n = len(killed)
            self.status_var.set(f"Stopped {n} process(es).")
            self._log(f"Program stopped ({n} process{'es' if n > 1 else ''}).")
        else:
            self.status_var.set("Not running.")
            self._log("No file_organizer program found.")

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    gui = OrganizerGUI()
    gui.run()
