# ThreadGame Example 20 - Pong

A complete, playable Pong match in a **real X11 window** demonstrating:
- **Window** creation and management via `threadgame.Window`
- Real-time frame pacing at ~60 FPS via `frame_now`, `frame_delta`, and `frame_pace`
- **Vec2** math for positions and velocities
- **AABB2D** collision detection between ball and paddles
- Drawable **Sprite** class for paddles and ball, plus text rendering (double-buffered, no flicker)
- Human vs AI: you control the left paddle, the computer plays the right paddle
- Scoring, automatic re-serve, and clean shutdown

Run:
```bash
python3 -m threadon --run examples/20_threadgame/main.th
```

Controls:
- `W` / `Up` - Move human paddle up
- `S` / `Down` - Move human paddle down
- `SPACE` - Serve (or just wait ~1.2 s and it serves automatically)
- `ESC` - Quit

## Window Backend

The `threadgame` library includes a real **X11 window backend** (`threadgame.native.x11`) that provides:
- `Window` and `WindowConfig` structs
- `window_open`, `window_close`, `window_is_open`, `window_poll_events`
- Drawing primitives: `window_clear`, `window_draw_rect`, `window_draw_circle`, `window_draw_line`, `window_draw_text`, `window_present`
- Input queries: `window_key_pressed`, `window_key_down`, `window_mouse_x`, etc.

The backend is a native C module using Xlib. It's located at `compiler/stdlib/threadgame/native/x11/`.

To use the window backend in your own code:
```threadon
import threadgame
from threadgame import Window, WindowConfig, window_open, window_close, ...

config: WindowConfig = window_config_default()
config.width = 800
config.height = 600
config.title = "My Game"

w: Window = window_open(config)
# ... game loop ...
w = window_close(w)
```
