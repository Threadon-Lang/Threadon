#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/keysym.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <math.h>

static Display* display = NULL;
static Window window = 0;
static GC gc = 0;
static Pixmap back_buffer = 0;
static int screen_num = 0;
static unsigned long black_pixel = 0;
static unsigned long white_pixel = 0;
static int window_width = 800;
static int window_height = 600;
static int running = 0;
static int keys_down[512] = {0};
static int keys_pressed[512] = {0};
static int keys_released[512] = {0};
static int mouse_buttons_down[8] = {0};
static int mouse_buttons_pressed[8] = {0};
static int mouse_buttons_released[8] = {0};
static double mouse_x = 0.0;
static double mouse_y = 0.0;
static double mouse_delta_x = 0.0;
static double mouse_delta_y = 0.0;
static XFontStruct* font = NULL;
static XFontStruct* font_medium = NULL;
static XFontStruct* font_large = NULL;

int tgx11_init(int width, int height, const char* title) {
    if (display) return 1;
    
    display = XOpenDisplay(NULL);
    if (!display) return 0;
    
    screen_num = DefaultScreen(display);
    black_pixel = BlackPixel(display, screen_num);
    white_pixel = WhitePixel(display, screen_num);
    
    window_width = width;
    window_height = height;
    
    window = XCreateSimpleWindow(display, RootWindow(display, screen_num),
                                 0, 0, width, height, 0,
                                 black_pixel, black_pixel);
    
    XStoreName(display, window, title);
    XSelectInput(display, window, ExposureMask | KeyPressMask | KeyReleaseMask | 
                               ButtonPressMask | ButtonReleaseMask | PointerMotionMask |
                               StructureNotifyMask);
    
    gc = XCreateGC(display, window, 0, NULL);
    XSetForeground(display, gc, white_pixel);
    
    // Create back buffer pixmap for double buffering
    back_buffer = XCreatePixmap(display, window, width, height, DefaultDepth(display, screen_num));
    
    // Load fixed-width fonts at a few sizes so text can scale a bit
    font = XLoadQueryFont(display, "fixed");
    font_medium = XLoadQueryFont(display, "9x15bold");
    font_large = XLoadQueryFont(display, "12x24");
    if (!font_medium) font_medium = font;
    if (!font_large) font_large = font_medium;
    if (font) {
        XSetFont(display, gc, font->fid);
    }
    
    XMapWindow(display, window);
    XFlush(display);
    
    running = 1;
    
    // Wait for MapNotify, then set focus
    XEvent evt;
    while (1) {
        XNextEvent(display, &evt);
        
        if (evt.type == MapNotify) {
            // Window is now visible, safe to set focus
            XSetInputFocus(display, window, RevertToParent, CurrentTime);
            XRaiseWindow(display, window);
            XFlush(display);
            break;
        }
    }
    
    return 1;
}

int tgx11_clear(double r, double g, double b, double a) {
    if (!display) return 0;
    unsigned long color = ((unsigned long)(r * 255) << 16) | 
                          ((unsigned long)(g * 255) << 8) | 
                          (unsigned long)(b * 255);
    XSetForeground(display, gc, color);
    XFillRectangle(display, back_buffer, gc, 0, 0, window_width, window_height);
    XSetForeground(display, gc, white_pixel);
    return 1;
}

int tgx11_draw_rect(double x, double y, double w, double h, double r, double g, double b, double a) {
    if (!display) return 0;
    unsigned long color = ((unsigned long)(r * 255) << 16) | 
                          ((unsigned long)(g * 255) << 8) | 
                          (unsigned long)(b * 255);
    XSetForeground(display, gc, color);
    XFillRectangle(display, back_buffer, gc, (int)x, (int)y, (unsigned int)w, (unsigned int)h);
    XSetForeground(display, gc, white_pixel);
    return 1;
}

int tgx11_draw_rect_outline(double x, double y, double w, double h, double r, double g, double b, double a, double thickness) {
    if (!display) return 0;
    unsigned long color = ((unsigned long)(r * 255) << 16) | 
                          ((unsigned long)(g * 255) << 8) | 
                          (unsigned long)(b * 255);
    XSetForeground(display, gc, color);
    XSetLineAttributes(display, gc, (int)thickness, LineSolid, CapButt, JoinMiter);
    XDrawRectangle(display, back_buffer, gc, (int)x, (int)y, (unsigned int)w, (unsigned int)h);
    XSetLineAttributes(display, gc, 1, LineSolid, CapButt, JoinMiter);
    XSetForeground(display, gc, white_pixel);
    return 1;
}

int tgx11_draw_circle(double x, double y, double radius, double r, double g, double b, double a) {
    if (!display) return 0;
    unsigned long color = ((unsigned long)(r * 255) << 16) | 
                          ((unsigned long)(g * 255) << 8) | 
                          (unsigned long)(b * 255);
    XSetForeground(display, gc, color);
    XFillArc(display, back_buffer, gc, (int)(x - radius), (int)(y - radius), 
             (unsigned int)(radius * 2), (unsigned int)(radius * 2), 0, 360 * 64);
    XSetForeground(display, gc, white_pixel);
    return 1;
}

int tgx11_draw_line(double x1, double y1, double x2, double y2, double r, double g, double b) {
    if (!display) return 0;
    unsigned long color = ((unsigned long)(r * 255) << 16) | 
                          ((unsigned long)(g * 255) << 8) | 
                          (unsigned long)(b * 255);
    XSetForeground(display, gc, color);
    XDrawLine(display, back_buffer, gc, (int)x1, (int)y1, (int)x2, (int)y2);
    XSetForeground(display, gc, white_pixel);
    return 1;
}

int tgx11_draw_text(double x, double y, const char* text, double r, double g, double b, int size) {
    if (!display || !text) return 0;
    unsigned long color = ((unsigned long)(r * 255) << 16) | 
                          ((unsigned long)(g * 255) << 8) | 
                          (unsigned long)(b * 255);
    XSetForeground(display, gc, color);
    
    XFontStruct* f = font;
    if (size >= 40 && font_large) {
        f = font_large;
    } else if (size >= 20 && font_medium) {
        f = font_medium;
    }
    if (f) {
        XSetFont(display, gc, f->fid);
        XDrawString(display, back_buffer, gc, (int)x, (int)y + f->ascent, text, strlen(text));
    }
    XSetForeground(display, gc, white_pixel);
    return 1;
}

int tgx11_present() {
    if (!display) return 0;
    
    // Copy back buffer to window (double buffering)
    XCopyArea(display, back_buffer, window, gc, 
              0, 0, window_width, window_height, 0, 0);
    XFlush(display);
    
    // Clear pressed/released arrays for next frame
    for (int i = 0; i < 512; i++) {
        keys_pressed[i] = 0;
        keys_released[i] = 0;
    }
    for (int i = 0; i < 8; i++) {
        mouse_buttons_pressed[i] = 0;
        mouse_buttons_released[i] = 0;
    }
    mouse_delta_x = 0.0;
    mouse_delta_y = 0.0;
    
    return 1;
}

int tgx11_get_width() {
    return window_width;
}

int tgx11_get_height() {
    return window_height;
}

int tgx11_is_running() {
    return running;
}

static int xkeysym_to_keycode(KeySym ks) {
    // Map common X11 keysyms to our key codes (matching threadgame constants)
    switch (ks) {
        case XK_Escape: return 256;
        case XK_Return: return 257;
        case XK_Tab: return 258;
        case XK_BackSpace: return 259;
        case XK_Insert: return 260;
        case XK_Delete: return 261;
        case XK_Right: return 262;
        case XK_Left: return 263;
        case XK_Down: return 264;
        case XK_Up: return 265;
        case XK_Page_Up: return 266;
        case XK_Page_Down: return 267;
        case XK_Home: return 268;
        case XK_End: return 269;
        case XK_Caps_Lock: return 280;
        case XK_Shift_L: return 340;
        case XK_Control_L: return 341;
        case XK_Alt_L: return 342;
        case XK_Meta_L: return 343;
        case XK_Shift_R: return 344;
        case XK_Control_R: return 345;
        case XK_Alt_R: return 346;
        case XK_Meta_R: return 347;
        case XK_space: return 32;
        case XK_exclam: return 33;
        case XK_quotedbl: return 34;
        case XK_numbersign: return 35;
        case XK_dollar: return 36;
        case XK_percent: return 37;
        case XK_ampersand: return 38;
        case XK_apostrophe: return 39;
        case XK_parenleft: return 40;
        case XK_parenright: return 41;
        case XK_asterisk: return 42;
        case XK_plus: return 43;
        case XK_comma: return 44;
        case XK_minus: return 45;
        case XK_period: return 46;
        case XK_slash: return 47;
        case XK_0: return 48;
        case XK_1: return 49;
        case XK_2: return 50;
        case XK_3: return 51;
        case XK_4: return 52;
        case XK_5: return 53;
        case XK_6: return 54;
        case XK_7: return 55;
        case XK_8: return 56;
        case XK_9: return 57;
        case XK_colon: return 58;
        case XK_semicolon: return 59;
        case XK_less: return 60;
        case XK_equal: return 61;
        case XK_greater: return 62;
        case XK_question: return 63;
        case XK_at: return 64;
        case XK_a: return 65;
        case XK_b: return 66;
        case XK_c: return 67;
        case XK_d: return 68;
        case XK_e: return 69;
        case XK_f: return 70;
        case XK_g: return 71;
        case XK_h: return 72;
        case XK_i: return 73;
        case XK_j: return 74;
        case XK_k: return 75;
        case XK_l: return 76;
        case XK_m: return 77;
        case XK_n: return 78;
        case XK_o: return 79;
        case XK_p: return 80;
        case XK_q: return 81;
        case XK_r: return 82;
        case XK_s: return 83;
        case XK_t: return 84;
        case XK_u: return 85;
        case XK_v: return 86;
        case XK_w: return 87;
        case XK_x: return 88;
        case XK_y: return 89;
        case XK_z: return 90;
        case XK_bracketleft: return 91;
        case XK_backslash: return 92;
        case XK_bracketright: return 93;
        case XK_asciicircum: return 94;
        case XK_underscore: return 95;
        case XK_grave: return 96;
        case XK_F1: return 290;
        case XK_F2: return 291;
        case XK_F3: return 292;
        case XK_F4: return 293;
        case XK_F5: return 294;
        case XK_F6: return 295;
        case XK_F7: return 296;
        case XK_F8: return 297;
        case XK_F9: return 298;
        case XK_F10: return 299;
        case XK_F11: return 300;
        case XK_F12: return 301;
        default: return 0;
    }
}

int tgx11_poll_events() {
    if (!display) return 0;
    
    XEvent evt;
    while (XPending(display)) {
        XNextEvent(display, &evt);
        
        
        switch (evt.type) {
            case KeyPress: {
                KeySym ks = XLookupKeysym(&evt.xkey, 0);
                int code = xkeysym_to_keycode(ks);
                
                if (code > 0 && code < 512) {
                    if (!keys_down[code]) keys_pressed[code] = 1;
                    keys_down[code] = 1;
                }
                break;
            }
            case KeyRelease: {
                KeySym ks = XLookupKeysym(&evt.xkey, 0);
                int code = xkeysym_to_keycode(ks);
                if (code > 0 && code < 512) {
                    keys_down[code] = 0;
                    keys_released[code] = 1;
                }
                break;
            }
            case ButtonPress: {
                int btn = evt.xbutton.button - 1;
                if (btn >= 0 && btn < 8) {
                    if (!mouse_buttons_down[btn]) mouse_buttons_pressed[btn] = 1;
                    mouse_buttons_down[btn] = 1;
                }
                break;
            }
            case ButtonRelease: {
                int btn = evt.xbutton.button - 1;
                if (btn >= 0 && btn < 8) {
                    mouse_buttons_down[btn] = 0;
                    mouse_buttons_released[btn] = 1;
                }
                break;
            }
            case MotionNotify: {
                double prev_x = mouse_x;
                double prev_y = mouse_y;
                mouse_x = evt.xmotion.x;
                mouse_y = evt.xmotion.y;
                mouse_delta_x = mouse_x - prev_x;
                mouse_delta_y = mouse_y - prev_y;
                break;
            }
            case ConfigureNotify: {
                window_width = evt.xconfigure.width;
                window_height = evt.xconfigure.height;
                // Recreate back buffer on resize
                if (back_buffer) XFreePixmap(display, back_buffer);
                back_buffer = XCreatePixmap(display, window, window_width, window_height, DefaultDepth(display, screen_num));
                break;
            }
            case Expose: {
                // Redraw from back buffer on expose
                if (back_buffer) {
                    XCopyArea(display, back_buffer, window, gc, 
                              0, 0, window_width, window_height, 0, 0);
                }
                break;
            }
            case DestroyNotify: {
                running = 0;
                break;
            }
        }
    }
    return 1;
}

// Input query functions (matching threadgame InputState API)
int tgx11_key_down(int key) {
    if (key < 0 || key >= 512) return 0;
    return keys_down[key];
}

int tgx11_key_pressed(int key) {
    if (key < 0 || key >= 512) return 0;
    return keys_pressed[key];
}

int tgx11_key_released(int key) {
    if (key < 0 || key >= 512) return 0;
    return keys_released[key];
}

int tgx11_mouse_down(int button) {
    if (button < 0 || button >= 8) return 0;
    return mouse_buttons_down[button];
}

int tgx11_mouse_pressed(int button) {
    if (button < 0 || button >= 8) return 0;
    return mouse_buttons_pressed[button];
}

int tgx11_mouse_released(int button) {
    if (button < 0 || button >= 8) return 0;
    return mouse_buttons_released[button];
}

double tgx11_mouse_x() {
    return mouse_x;
}

double tgx11_mouse_y() {
    return mouse_y;
}

double tgx11_mouse_delta_x() {
    return mouse_delta_x;
}

double tgx11_mouse_delta_y() {
    return mouse_delta_y;
}

int tgx11_shutdown() {
    if (!display) return 1;
    
    if (font_large && font_large != font && font_large != font_medium)
        XUnloadFont(display, font_large->fid);
    if (font_medium && font_medium != font)
        XUnloadFont(display, font_medium->fid);
    if (font) XUnloadFont(display, font->fid);
    if (back_buffer) XFreePixmap(display, back_buffer);
    if (gc) XFreeGC(display, gc);
    if (window) XDestroyWindow(display, window);
    XCloseDisplay(display);
    
    display = NULL;
    window = 0;
    gc = 0;
    back_buffer = 0;
    font = NULL;
    font_medium = NULL;
    font_large = NULL;
    running = 0;
    
    return 1;
}
