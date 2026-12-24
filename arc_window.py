"""
ARC Desktop Window - Milestone M18

A small window for the same session as the terminal: ``python arc.py --window``. It adds no command and no permission.
What you type goes to ``arc.Session``, and every plan comes back here as a question.

Design rules:
  - Commands run on a worker thread, one at a time, so the window keeps answering. Only the main thread touches Tk.
  - A plan runs only after a click on "Yes, do this" (or Tab to it and Space). Enter, Escape and closing the window
    mean no. "Yes" is not active until the whole plan has been on screen and half a second has passed, so a key or
    click meant for something else can't answer it.
  - The plan is the same text as in the terminal (``permission.render_request``), in a plain text field that shows no
    formatting, links or pictures. A plan that can't be shown in full is refused.

Limits: another program running as the same user can send clicks to this window, as it can type into a terminal. Other
windows can cover this one; ARC doesn't check that. ARC can't undo a step that is running when the window is closed.
"""

import os
import queue
import sys
import threading
import time

from activity_report import plain_line
from permission import ApprovalDecision, PermissionRequest, PlanApprover, announce_exact_open, render_request

YES_DELAY = 0.5  # seconds
_POLL_MS = 40
# In the taskbar too, so that you can see from another app what ARC is doing.
_TITLE_READY, _TITLE_WORKING, _TITLE_ASKING = "ARC", "ARC is working", "ARC needs your answer"
_EXIT_COMMANDS = ("exit", "quit", "close")
_BUTTONS = ("Help", "Continue", "Routines", "History", "Folders", "Sites", "Windows", "Trace")


class Question:
    """One plan waiting for one answer. The first answer counts."""

    def __init__(self, text: str):
        self.text = text
        self._lock = threading.Lock()
        self._answered = threading.Event()
        self._yes = False

    def answer(self, yes: bool) -> bool:
        """Give an answer. Returns the one that counts, which can be an earlier one."""
        with self._lock:
            if not self._answered.is_set():
                self._yes = yes is True
                self._answered.set()
            return self._yes

    def wait(self) -> bool:
        self._answered.wait()
        return self._yes


class WindowApprover(PlanApprover):
    """
    Hands each plan to the window and waits for the answer. An app or website that the user named exactly is
    announced instead, as in the terminal. ``post`` must be safe to call from the worker thread.
    """

    def __init__(self, post):
        self._post = post
        self._lock = threading.Lock()
        self._open_question = None
        self._closed = False

    def decide(self, request: PermissionRequest) -> ApprovalDecision:
        shown = render_request(request)  # raises if the plan cannot be shown in full
        with self._lock:
            if self._closed:
                return ApprovalDecision.DENIED
            opens = announce_exact_open(request)
            if opens is not None:
                self._post("say", opens)
                return ApprovalDecision.APPROVED
            question = self._open_question = Question(shown)
        self._post("ask", question)
        return ApprovalDecision.APPROVED if question.wait() else ApprovalDecision.DENIED

    def close(self) -> None:
        """Answer no, now and from now on."""
        with self._lock:
            self._closed = True
            question = self._open_question
        if question is not None:
            question.answer(False)


class Worker(threading.Thread):
    """Runs the session. Everything it has to tell goes through ``post(kind, value)``."""

    def __init__(self, make_session, post):
        super().__init__(name="arc-session", daemon=True)
        self.approver = WindowApprover(post)
        self._make_session, self._post = make_session, post
        self._commands = queue.Queue()

    def send(self, command) -> None:
        """Run ``command`` after the current one. None ends the thread."""
        self._commands.put(command)

    def run(self) -> None:
        try:
            session = self._make_session(self.approver)
            session.start(lambda text: self._post("say", text))
        except Exception as exc:
            self._post("say", f"ARC could not start: {plain_line(exc)}")
            self._post("ended", None)
            return
        while True:
            self._post("ready", None)
            command = self._commands.get()
            if command is None:
                break
            try:
                self._post("say", session.answer(command))
            except Exception as exc:
                self._post("say", f"Error: {plain_line(exc)}")
            if command.lower() in _EXIT_COMMANDS:
                break
        self._post("ended", None)


class ArcWindow:
    """The Tk side. Create it and call it only on the main thread."""

    def __init__(self, root, make_session, mode_text):
        from tkinter import ttk

        self.root = root
        self._events = queue.Queue()
        self._worker = Worker(make_session, lambda kind, value: self._events.put((kind, value)))
        self._question, self._asked_at, self._seen = None, 0.0, False
        self._closing = self._ended = False
        self._next_poll = None
        self._typed, self._recalled = [], 0

        root.geometry("860x620")
        root.minsize(720, 420)
        root.protocol("WM_DELETE_WINDOW", self.close)

        # Packed from the bottom up, so that a small window cuts the conversation and never the buttons.
        self.status = ttk.Label(root, padding=(10, 4))
        self.status.pack(side="bottom", fill="x")
        shortcuts = ttk.Frame(root, padding=(8, 0))
        shortcuts.pack(side="bottom", fill="x")
        self.shortcuts = [ttk.Button(shortcuts, text=name, command=lambda name=name: self.send(name.lower()))
                          for name in _BUTTONS]
        for button in self.shortcuts:
            button.pack(side="left", padx=2)
        line = ttk.Frame(root, padding=8)
        line.pack(side="bottom", fill="x")
        self.entry = ttk.Entry(line, font="TkFixedFont")
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", lambda _event: self.send(self.entry.get()))
        self.entry.bind("<Up>", lambda _event: self._recall(-1))
        self.entry.bind("<Down>", lambda _event: self._recall(1))
        self.run_button = ttk.Button(line, text="Send", command=lambda: self.send(self.entry.get()))
        self.run_button.pack(side="left", padx=(6, 0))

        self.panel = ttk.Frame(root, padding=8, relief="solid", borderwidth=1)
        answers = ttk.Frame(self.panel)
        answers.pack(side="bottom", fill="x", pady=(6, 0))
        self.no = ttk.Button(answers, text="No", command=lambda: self.reply(False))
        self.no.pack(side="left")
        self.yes = ttk.Button(answers, text="Yes, do this", command=lambda: self.reply(True))
        self.yes.pack(side="left", padx=6)
        self.hint = ttk.Label(answers)
        self.hint.pack(side="left", padx=6)
        self.plan = self._text(self.panel, height=8, wrap="char")
        for widget in (self.panel, self.no, self.yes, self.plan):
            widget.bind("<Escape>", lambda _event: self.reply(False))
        self.no.bind("<Return>", lambda _event: self.reply(False))
        self.yes.bind("<Return>", lambda _event: self.reply(False))

        self.talk = self._text(root, height=10, wrap="word")
        self.talk.tag_configure("typed", font="TkHeadingFont", spacing1=8)

        self.say(mode_text)
        self._set_busy(True, "Starting...")
        self._worker.start()
        self._poll()

    @staticmethod
    def _text(parent, height, wrap):
        """A read-only text field with a scroll bar. Text can still be selected and copied."""
        import tkinter as tk
        from tkinter import ttk

        frame = ttk.Frame(parent)
        frame.pack(side="top", fill="both", expand=True)
        text = tk.Text(frame, height=height, wrap=wrap, state="disabled", font="TkFixedFont", padx=8, pady=6)
        bar = ttk.Scrollbar(frame, command=text.yview)
        text.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        text.bind("<Button-1>", lambda _event: text.focus_set())
        return text

    # ---- conversation ----

    def say(self, message, tag=()):
        self.talk.configure(state="normal")
        self.talk.insert("end", message.strip("\n") + "\n\n", tag)
        self.talk.configure(state="disabled")
        self.talk.see("end")

    def send(self, typed):
        command = typed.strip()
        if not command or self._busy:
            return
        self.entry.delete(0, "end")
        self._typed.append(command)
        self._recalled = len(self._typed)
        self.say("> " + command, "typed")
        self._set_busy(True, "Working...")
        self._worker.send(command)

    def _recall(self, step):
        """Up and Down: earlier lines, as in a terminal."""
        if self._busy or not self._typed:
            return "break"
        self._recalled = min(max(self._recalled + step, 0), len(self._typed))
        self.entry.delete(0, "end")
        self.entry.insert(0, (self._typed + [""])[self._recalled])
        return "break"

    def _set_busy(self, busy, status):
        self._busy = busy
        self.root.title(_TITLE_WORKING if busy else _TITLE_READY)
        for widget in (self.entry, self.run_button, *self.shortcuts):
            widget.state(["disabled" if busy else "!disabled"])
        self.status.configure(text=status)
        if not busy:
            self.entry.focus_set()

    # ---- the question ----

    def _ask(self, question):
        self._question, self._asked_at, self._seen = question, time.monotonic(), False
        self.plan.configure(state="normal")
        self.plan.delete("1.0", "end")
        self.plan.insert("1.0", question.text)
        self.plan.configure(state="disabled", height=min(max(question.text.count("\n") + 2, 5), 14))
        self.plan.yview_moveto(0)
        self.yes.state(["disabled"])
        self.panel.pack(side="bottom", fill="x", padx=8, pady=4, before=self.talk.master)
        self.root.title(_TITLE_ASKING)
        self.status.configure(text="Waiting for your answer. Nothing in this plan has run.")
        self.root.update_idletasks()
        self.talk.see("end")
        self.no.focus_set()
        self.root.bell()

    def _update_question(self):
        """Make Yes available once the whole plan has been on screen."""
        self._seen = self._seen or (self.plan.winfo_viewable() and self.plan.winfo_height() > 1
                                    and self.plan.yview()[1] >= 1.0)
        ready = self._seen and time.monotonic() - self._asked_at >= YES_DELAY
        self.yes.state(["!disabled" if ready else "disabled"])
        self.hint.configure(text="" if self._seen else "Scroll down to see the whole plan.")

    def reply(self, yes):
        question = self._question
        if question is None or (yes and self.yes.instate(["disabled"])):
            return "break"
        self._question = None
        self.panel.pack_forget()
        self.root.title(_TITLE_WORKING)
        self.say(question.text + ("\nYou answered yes." if question.answer(yes) else "\nYou answered no."))
        self.status.configure(text="Working...")
        return "break"

    # ---- events and closing ----

    def _poll(self):
        while True:
            try:
                kind, value = self._events.get_nowait()
            except queue.Empty:
                break
            if kind == "say":
                self.say(value)
            elif kind == "ask" and not self._closing:  # closing has already answered it with no
                self._ask(value)
            elif kind == "ready" and not self._closing:
                self._set_busy(False, "Ready. Type what you want, or press Help.")
            elif kind == "ended":
                self._ended = True
                if self._closing or self._typed:  # after "exit"; a failed start stays readable
                    self._destroy()
                    return
                self.status.configure(text="ARC is not running. Close this window.")
                self.root.title("ARC is not running")
        if self._question is not None:
            self._update_question()
        self._next_poll = self.root.after(_POLL_MS, self._poll)

    def _destroy(self):
        if self._next_poll is not None:  # else it would look at widgets that are gone
            self.root.after_cancel(self._next_poll)
        self.root.destroy()

    def close(self):
        """The close button. Waits for a step that is running, unless it is pressed again."""
        if self._closing or self._ended:
            self._destroy()
            return
        self._closing = True
        self.reply(False)
        self._worker.approver.close()
        self._worker.send(None)
        self._set_busy(True, "Closing when the current command ends. Close again to stop waiting: "
                             "part of the command may have run.")


def start_tk():
    """
    The first Tk window. The installed ARC has its own copy of Tk's files and must say where they are, but only while
    Tk starts: a program that ARC opens would inherit these variables, and other Tk programs would break.
    """
    import tkinter as tk

    packed = getattr(sys, "_MEIPASS", None)  # set by PyInstaller
    folders = {"TCL_LIBRARY": "_tcl_data", "TK_LIBRARY": "_tk_data"} if packed else {}
    before = {name: os.environ.get(name) for name in folders}
    os.environ.update({name: os.path.join(packed, folder) for name, folder in folders.items()})
    try:
        return tk.Tk()
    finally:
        for name, value in before.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def show_window(make_session, mode_text):
    """Open the window and return when it closes. Raises RuntimeError if there is no screen to show it on."""
    import tkinter as tk

    try:
        root = start_tk()
    except tk.TclError as exc:
        raise RuntimeError(str(exc)) from exc
    ArcWindow(root, make_session, mode_text)
    root.mainloop()
