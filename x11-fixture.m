#import <AppKit/AppKit.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/XTest.h>
#include <X11/extensions/Xfixes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

enum { WIDTH = 480, HEIGHT = 280 };
static void fail(const char *message) { fprintf(stderr, "%s\n", message); exit(1); }

static void render(Display *d, Window w, GC gc, const char *label,
                   const char *value, int editing, int submitted) {
  XClearWindow(d, w);
  XDrawString(d, w, gc, 45, 55, label, (int)strlen(label));
  XDrawString(d, w, gc, 45, 84, "Synthetic input", 15);
  XDrawRectangle(d, w, gc, 45, 95, 390, 35);
  if (editing) XDrawRectangle(d, w, gc, 47, 97, 386, 31);
  XDrawString(d, w, gc, 55, 118, value, (int)strlen(value));
  XDrawRectangle(d, w, gc, 45, 160, 120, 42);
  XDrawString(d, w, gc, 70, 186, "Submit", 6);
  if (submitted) XDrawString(d, w, gc, 45, 235, "Verified submission", 19);
  XFlush(d);
}

static void serve(Display *d, const char *label) {
  int screen = DefaultScreen(d);
  Window w = XCreateSimpleWindow(d, RootWindow(d, screen), 0, 0, WIDTH, HEIGHT,
                                0, BlackPixel(d, screen), WhitePixel(d, screen));
  XStoreName(d, w, label);
  XSelectInput(d, w, ExposureMask | ButtonPressMask | KeyPressMask | PointerMotionMask);
  XMapWindow(d, w);
  XSetInputFocus(d, w, RevertToParent, CurrentTime);
  XSync(d, False);
  GC gc = XCreateGC(d, w, 0, NULL);
  XSetForeground(d, gc, BlackPixel(d, screen));
  char value[33] = "";
  size_t length = 0;
  int editing = 0, submitted = 0;
  render(d, w, gc, label, value, editing, submitted);
  puts("ready");
  fflush(stdout);
  for (;;) {
    XEvent e;
    XNextEvent(d, &e);
    if (e.type == MotionNotify) {
      printf("move %d %d\n", e.xmotion.x, e.xmotion.y);
      fflush(stdout);
      continue;
    }
    if (e.type == ButtonPress && e.xbutton.button == 1) {
      int x = e.xbutton.x, y = e.xbutton.y;
      if (x >= 45 && x <= 435 && y >= 95 && y <= 130) {
        editing = 1;
        XSetInputFocus(d, w, RevertToParent, CurrentTime);
        puts("field-click");
      } else if (editing && x >= 45 && x <= 165 && y >= 160 && y <= 202) {
        editing = 0;
        submitted = 1;
        printf("submitted %s\n", value);
      }
      fflush(stdout);
    }
    if (e.type == KeyPress && editing && length < sizeof(value) - 1) {
      char input[8];
      int count = XLookupString(&e.xkey, input, sizeof(input), NULL, NULL);
      if (count == 1 && input[0] >= 'a' && input[0] <= 'z') {
        value[length++] = input[0];
        value[length] = 0;
        printf("key %c\n", input[0]);
        fflush(stdout);
      }
    }
    render(d, w, gc, label, value, editing, submitted);
  }
}

static void move(Display *d, int x, int y) {
  if (!XTestFakeMotionEvent(d, DefaultScreen(d), x, y, CurrentTime)) fail("pointer move failed");
}
static void click(Display *d) {
  if (!XTestFakeButtonEvent(d, 1, True, CurrentTime)
      || !XTestFakeButtonEvent(d, 1, False, CurrentTime)) fail("click failed");
}

static unsigned channel(unsigned long pixel, unsigned long mask) {
  unsigned shift = 0;
  while (((mask >> shift) & 1) == 0) shift++;
  unsigned long max = mask >> shift;
  return (unsigned)(((pixel & mask) >> shift) * 255 / max);
}

static void screenshot(Display *d, const char *path) {
  XImage *image = XGetImage(d, DefaultRootWindow(d), 0, 0, WIDTH, HEIGHT, AllPlanes, ZPixmap);
  XFixesCursorImage *cursor = XFixesGetCursorImage(d);
  FILE *out = fopen(path, "wb");
  if (!image || !cursor || !out) fail("could not capture display");
  fprintf(out, "P6\n%d %d\n255\n", WIDTH, HEIGHT);
  for (int y = 0; y < HEIGHT; y++) {
    for (int x = 0; x < WIDTH; x++) {
      unsigned long pixel = XGetPixel(image, x, y);
      unsigned char rgb[3] = { channel(pixel, image->red_mask),
        channel(pixel, image->green_mask), channel(pixel, image->blue_mask) };
      int cx = x - ((int)cursor->x - cursor->xhot);
      int cy = y - ((int)cursor->y - cursor->yhot);
      if (cx >= 0 && cx < cursor->width && cy >= 0 && cy < cursor->height) {
        unsigned long p = cursor->pixels[cy * cursor->width + cx];
        unsigned alpha = (p >> 24) & 255;
        for (int c = 0; c < 3; c++) {
          rgb[c] = (unsigned char)(((p >> (16 - 8 * c)) & 255) + rgb[c] * (255 - alpha) / 255);
        }
      }
      fwrite(rgb, 1, 3, out);
    }
  }
  if (fclose(out) != 0) fail("could not write display capture");
  XFree(cursor);
  XDestroyImage(image);
}

int main(int argc, char **argv) {
  if (argc < 2) fail("Missing command");
  if (!strcmp(argv[1], "host-state")) {
    @autoreleasepool {
      CGEventRef event = CGEventCreate(NULL);
      if (!event) fail("could not read Mac pointer");
      CGPoint position = CGEventGetLocation(event);
      CFRelease(event);
      NSRunningApplication *foreground = NSWorkspace.sharedWorkspace.frontmostApplication;
      if (!foreground) fail("could not read the foreground application");
      printf("%d %.0f %.0f\n", foreground.processIdentifier, position.x, position.y);
    }
    return 0;
  }
  const char *name = getenv("DISPLAY");
  if (!name || name[0] != ':') fail("Use a local isolated X display");
  Display *d = XOpenDisplay(name);
  if (!d) fail("Could not open isolated X display");
  if (!strcmp(argv[1], "serve") && argc == 3) serve(d, argv[2]);
  else if (!strcmp(argv[1], "move") && argc == 4) {
    move(d, atoi(argv[2]), atoi(argv[3]));
  } else if (!strcmp(argv[1], "type") && argc == 3) {
    click(d);
    for (const char *p = argv[2]; *p; p++) {
      if (*p < 'a' || *p > 'z') fail("Fixture input must be lowercase ASCII");
      KeyCode code = XKeysymToKeycode(d, XK_a + (*p - 'a'));
      if (!code || !XTestFakeKeyEvent(d, code, True, CurrentTime)
          || !XTestFakeKeyEvent(d, code, False, CurrentTime)) fail("typing failed");
      XSync(d, False);
      usleep(25000);
    }
  } else if (!strcmp(argv[1], "click")) click(d);
  else if (!strcmp(argv[1], "screenshot") && argc == 3) screenshot(d, argv[2]);
  else fail("Unknown fixture command");
  XSync(d, False);
  XCloseDisplay(d);
}
