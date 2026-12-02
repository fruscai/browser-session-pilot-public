"""Two owned graphical X11 fixtures with independent saved-state verification."""
from ctypes import (CDLL, POINTER, Structure, byref, c_char_p, c_int, c_uint,
                    c_long, c_ulong, c_void_p, create_string_buffer)
from pathlib import Path
import sys
import time

x11 = CDLL("libX11.so.6")


def bind(name, result, *args):
    function = getattr(x11, name)
    function.restype = result
    function.argtypes = args
    return function


class InputEvent(Structure):
    # XButtonEvent and XKeyEvent have identical layouts up to same_screen.
    _fields_ = [
        ("type", c_int), ("serial", c_ulong), ("send_event", c_int), ("display", c_void_p),
        ("window", c_ulong), ("root", c_ulong), ("subwindow", c_ulong), ("time", c_ulong),
        ("x", c_int), ("y", c_int), ("x_root", c_int), ("y_root", c_int),
        ("state", c_uint), ("detail", c_uint), ("same_screen", c_int),
    ]


def run(variant, proof):
    display = bind("XOpenDisplay", c_void_p, c_char_p)(None)
    if not display:
        raise RuntimeError("Cannot open fixture display")
    root = bind("XDefaultRootWindow", c_ulong, c_void_p)(display)
    window = bind("XCreateSimpleWindow", c_ulong, c_void_p, c_ulong, c_int, c_int,
                  c_uint, c_uint, c_uint, c_ulong, c_ulong)(
                      display, root, 20, 30, 560, 330, 0, 0, 0xf8f8f8)
    bind("XStoreName", c_int, c_void_p, c_ulong, c_char_p)(display, window, variant.encode())
    bind("XSelectInput", c_int, c_void_p, c_ulong, c_long)(display, window, 1 | 4 | 8 | 32768)
    bind("XMapRaised", c_int, c_void_p, c_ulong)(display, window)
    synchronize = bind("XSync", c_int, c_void_p, c_int)
    synchronize(display, 0)
    gc = bind("XCreateGC", c_void_p, c_void_p, c_ulong, c_ulong, c_void_p)(display, window, 0, None)
    bind("XSetForeground", c_int, c_void_p, c_void_p, c_ulong)(display, gc, 0x101820)
    clear = bind("XClearWindow", c_int, c_void_p, c_ulong)
    draw = bind("XDrawString", c_int, c_void_p, c_ulong, c_void_p, c_int, c_int, c_char_p, c_int)
    rectangle = bind("XDrawRectangle", c_int, c_void_p, c_ulong, c_void_p, c_int, c_int, c_uint, c_uint)
    flush = bind("XFlush", c_int, c_void_p)
    next_event = bind("XNextEvent", c_int, c_void_p, c_void_p)
    focus = bind("XSetInputFocus", c_int, c_void_p, c_ulong, c_int, c_ulong)
    lookup = bind("XLookupString", c_int, POINTER(InputEvent), c_char_p, c_int, c_void_p, c_void_p)
    origin = 42 if variant == "records" else 83
    done_x = 352
    scrolled = selected = held = moved = saved = ready = False
    typed = ""
    event_buffer = (c_long * 24)()

    def text(x, y, label):
        value = label.encode()
        draw(display, window, gc, x, y, value, len(value))

    def box(x, y, width, label):
        rectangle(display, window, gc, x, y, width, 35)
        text(x + 12, y + 22, label)

    def contains(event, x, y, width):
        return x <= event.x <= x + width and y <= event.y <= y + 35

    while True:
        clear(display, window)
        text(origin, 37, f"OWNED WORKSPACE: {variant.upper()}")
        if variant == "records":
            text(origin, 64, "Scroll down over the list, then click Cedar.")
            box(origin, 105, 140, "Cedar" if scrolled else "Atlas")
            box(origin, 148, 140, "Elm" if scrolled else "Birch")
            if selected:
                box(origin, 211, 260, "Cedar label: " + typed)
                text(origin, 268, "Type the new label. Ctrl+S saves.")
        else:
            text(origin, 64, "Drag Finch to Done, then Ctrl+S saves.")
            if not moved:
                box(origin, 105, 120, "Finch")
            box(done_x, 105, 120, "Done: Finch" if moved else "Done")
        if saved:
            text(origin, 302, "VERIFIED SAVED")
        flush(display)
        if not ready:
            synchronize(display, 0)
            proof.with_suffix(".ready").touch()
            ready = True
        next_event(display, byref(event_buffer))
        event = InputEvent.from_buffer(event_buffer)
        if event.type in (4, 5):
            with proof.with_suffix(".events").open("a") as trace:
                print(event.type, event.x, event.y, event.detail, time.monotonic_ns(), file=trace)
            if event.type == 4 and event.detail in (1, 5):
                focus(display, window, 2, 0)
            if variant == "records":
                if event.type == 4 and event.detail == 5 and origin <= event.x <= origin + 140:
                    scrolled = True
                if event.type == 4 and event.detail == 1 and scrolled and contains(event, origin, 105, 140):
                    selected = True
            elif event.detail == 1:
                if event.type == 4:
                    held = contains(event, origin, 105, 120)
                else:
                    moved = moved or (held and contains(event, done_x, 105, 120))
                    held = False
        elif event.type == 2:
            buffer = create_string_buffer(8)
            count = lookup(byref(event), buffer, 8, None, None)
            value = buffer.raw[:count]
            if value == b"\x13":
                if (variant == "records" and selected and typed == "mint") or (variant == "board" and moved):
                    proof.write_text("cedar=mint" if variant == "records" else "finch=done")
                    saved = True
            elif variant == "records" and selected and count == 1:
                if value in (b"\x08", b"\x7f"):
                    typed = typed[:-1]
                elif 32 <= value[0] < 127 and len(typed) < 24:
                    typed += value.decode()


run(sys.argv[1], Path(sys.argv[2]))
