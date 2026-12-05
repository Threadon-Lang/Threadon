# threadgame

A comprehensive pure-Threadon game development library. No external dependencies required.

```threadon
import threadgame

def main() -> Int32
    # Create a scene
    scene: threadgame.Scene = threadgame.scene_new("MyGame", 800.0, 600.0)
    
    # Create entities with transforms
    scene.world, entity = threadgame.world_create_entity(scene.world)
    
    # Game loop
    last_time: Float64 = threadgame.frame_now()
    while true:
        now: Float64 = threadgame.frame_now()
        dt: Float64 = threadgame.frame_delta(now, last_time)
        last_time = now
        scene = threadgame.scene_update(scene, dt)
        
        # Update game logic
        if threadgame.input_key_pressed(scene.input, threadgame.Key.Escape):
            break
        
        # Render using scene.camera
        render_scene(scene)
        threadgame.frame_pace(now, 1.0 / 60.0)  # target 60 FPS
    
    return 0
```

## Installation

Place the `threadgame` folder in your Threadon stdlib directory, or import directly:

```threadon
import threadgame
from threadgame import Vec2, Transform2D, GameTime, Camera2D, AABB2D, Entity
```

## Modules Overview

| Module | Description |
|--------|-------------|
| **Math** | Easing, interpolation, angle utilities, noise |
| **Transforms** | 2D/3D transforms with position, rotation, scale |
| **Matrices** | 3x3 (2D) and 4x4 (3D) matrix operations |
| **Camera** | 2D camera with world↔screen conversion |
| **GameTime** | Variable/fixed timestep, timers, time scaling |
| **Input** | Keyboard, mouse, gamepad state management |
| **ECS** | Entity Component System (World, Entity, Archetype) |
| **Collision** | AABB, Circle, Ray, SAT collision detection |
| **Sprites** | Sprite rendering with UV regions, color, flip |
| **Animation** | Frame-based animation with easing support |
| **Particles** | GPU-friendly particle emitter system |
| **Scenes** | Scene management with integrated systems |
| **Audio** | Basic audio playback with 2D positioning |
| **Tilemaps** | Grid-based tilemap with solid tiles |
| **UI** | Immediate-mode UI helpers (buttons, rects) |
| **Random** | Game-oriented random utilities |
| **Noise** | Perlin-style value noise + FBM |
| **Pathfinding** | A* pathfinding API (stub) |
| **Debug** | Debug drawing for lines, circles, AABBs |

---

## Math Functions

### Constants
```threadon
tau()        -> Float64  # 2 * pi
half_pi()    -> Float64  # pi / 2
quarter_pi() -> Float64  # pi / 4
```

### Angle Utilities
```threadon
deg2rad(deg: Float64)       -> Float64
rad2deg(rad: Float64)       -> Float64
normalize_angle_rad(a: Float64) -> Float64   # [-pi, pi]
normalize_angle_deg(a: Float64) -> Float64   # [-180, 180]
angle_diff_rad(a, b: Float64) -> Float64     # Shortest difference
angle_diff_deg(a, b: Float64) -> Float64
```

### Interpolation & Easing
```threadon
lerp(a, b, t: Float64)           -> Float64
lerp_unclamped(a, b, t: Float64) -> Float64
smoothstep(edge0, edge1, x: Float64) -> Float64
smootherstep(edge0, edge1, x: Float64) -> Float64

# Quadratic
ease_in_quad(t) ease_out_quad(t) ease_in_out_quad(t)
# Cubic
ease_in_cubic(t) ease_out_cubic(t) ease_in_out_cubic(t)
# Quartic
ease_in_quart(t) ease_out_quart(t) ease_in_out_quart(t)
# Sine
ease_in_sine(t) ease_out_sine(t) ease_in_out_sine(t)
# Exponential
ease_in_expo(t) ease_out_expo(t) ease_in_out_expo(t)
# Circular
ease_in_circ(t) ease_out_circ(t) ease_in_out_circ(t)
# Back
ease_in_back(t) ease_out_back(t) ease_in_out_back(t)
# Elastic
ease_in_elastic(t) ease_out_elastic(t) ease_in_out_elastic(t)
# Bounce
ease_in_bounce(t) ease_out_bounce(t) ease_in_out_bounce(t)
```

### Angle Lerp
```threadon
lerp_angle(a, b, t: Float64) -> Float64  # Shortest path interpolation
```

---

## 2D Transforms

```threadon
struct Transform2D:
    position: Vec2
    rotation: Float64
    scale: Vec2

transform2d_identity() -> Transform2D
transform2d(pos: Vec2, rot: Float64, scale: Vec2) -> Transform2D
transform2d_from_values(x, y, rot, sx, sy: Float64) -> Transform2D
transform2d_mul(a, b: Transform2D) -> Transform2D     # Compose: a * b
transform2d_inverse(t: Transform2D) -> Transform2D
transform2d_transform_point(t: Transform2D, p: Vec2) -> Vec2
transform2d_transform_vector(t: Transform2D, v: Vec2) -> Vec2
transform2d_lerp(a, b: Transform2D, t: Float64) -> Transform2D
```

---

## 3D Transforms

```threadon
struct Transform3D:
    position: Vec3
    rotation: Vec3  # Euler angles (radians)
    scale: Vec3

transform3d_identity() -> Transform3D
transform3d(pos: Vec3, rot: Vec3, scale: Vec3) -> Transform3D
```

---

## Matrices

### Mat3 (2D)
```threadon
mat3_identity() -> Mat3
mat3_translation(t: Vec2) -> Mat3
mat3_rotation(angle: Float64) -> Mat3
mat3_scale(s: Vec2) -> Mat3
mat3_mul(a, b: Mat3) -> Mat3
mat3_transform_point(m: Mat3, v: Vec2) -> Vec2
mat3_transform_vector(m: Mat3, v: Vec2) -> Vec2
mat3_from_transform(t: Transform2D) -> Mat3
mat3_inverse(m: Mat3) -> Mat3
```

### Mat4 (3D)
```threadon
mat4_identity() -> Mat4
mat4_translation(t: Vec3) -> Mat4
mat4_scale(s: Vec3) -> Mat4
mat4_mul(a, b: Mat4) -> Mat4
```

---

## Camera2D

```threadon
struct Camera2D:
    transform: Transform2D
    zoom: Float64
    viewport_width: Float64
    viewport_height: Float64

camera2d(pos: Vec2, rot: Float64, zoom: Float64, vw, vh: Float64) -> Camera2D
camera2d_default(vw, vh: Float64) -> Camera2D
camera2d_get_view_matrix(cam: Camera2D) -> Mat3
camera2d_get_projection_matrix(cam: Camera2D) -> Mat3
camera2d_world_to_screen(cam: Camera2D, world: Vec2) -> Vec2
camera2d_screen_to_world(cam: Camera2D, screen: Vec2) -> Vec2
```

---

## GameTime

```threadon
struct GameTime:
    total_time: Float64
    delta_time: Float64
    frame_count: Int64
    time_scale: Float64
    fixed_delta_time: Float64
    accumulator: Float64

gametime_new(fixed_dt: Float64) -> GameTime
gametime_update(gt: GameTime, real_dt: Float64) -> GameTime
gametime_should_fixed_update(gt: GameTime) -> Bool
gametime_consume_fixed_step(gt: GameTime) -> GameTime
gametime_set_time_scale(gt: GameTime, scale: Float64) -> GameTime
```

### Frame pacing

```threadon
frame_now() -> Float64
frame_delta(now: Float64, last_time: Float64, max_delta: Float64 = 0.05) -> Float64
frame_pace(frame_start: Float64, target_dt: Float64) -> Int64  # ms slept
```

`frame_now` reads the monotonic clock, `frame_delta` returns a clamped
delta (safe against pauses and window drags), and `frame_pace` sleeps for
the remainder of the target frame so the loop runs in real time.

### Timer
```threadon
struct Timer:
    duration: Float64
    elapsed: Float64
    running: Bool
    loop: Bool

timer_new(duration: Float64, loop: Bool) -> Timer
timer_update(t: Timer, dt: Float64) -> Timer
timer_reset(t: Timer) -> Timer
timer_stop(t: Timer) -> Timer
timer_progress(t: Timer) -> Float64  # 0-1
timer_finished(t: Timer) -> Bool
```

---

## Input

```threadon
enum Key: Space=32, A=65, ..., Escape=256, Enter=257, Arrow keys=262-265, F1-F12=290-301, modifiers=340-347
enum MouseButton: Left=0, Right=1, Middle=2, ...
enum GamepadButton: A=0, B=1, X=2, Y=3, LB=4, RB=5, ...
enum GamepadAxis: LeftX=0, LeftY=1, RightX=2, RightY=3, LT=4, RT=5

struct InputState:
    keys_down, keys_pressed, keys_released: [Bool; 512]
    mouse_buttons_down, _pressed, _released: [Bool; 8]
    mouse_position, mouse_delta, mouse_scroll: Vec2
    gamepads_connected: [Bool; 4]
    gamepad_buttons_down, _pressed, _released: [[Bool; 14]; 4]
    gamepad_axes: [[Float64; 6]; 4]

input_new() -> InputState
input_begin_frame(input: InputState) -> InputState  # Clears pressed/released

input_key_down(input, Key) -> Bool
input_key_pressed(input, Key) -> Bool
input_key_released(input, Key) -> Bool
input_mouse_down(input, MouseButton) -> Bool
input_mouse_pressed(input, MouseButton) -> Bool
input_mouse_released(input, MouseButton) -> Bool
input_gamepad_down(input, gamepad_idx, GamepadButton) -> Bool
input_gamepad_pressed(input, gamepad_idx, GamepadButton) -> Bool
input_gamepad_axis(input, gamepad_idx, GamepadAxis) -> Float64
```

---

## ECS (Entity Component System)

```threadon
struct Entity:
    id: Int64
    version: Int32

struct World:
    # Internal storage for 10000 entities, 32 component types, 256 archetypes

world_new() -> World
world_create_entity(w: World) -> (World, Entity)
world_destroy_entity(w: World, e: Entity) -> World
world_is_alive(w: World, e: Entity) -> Bool
```

---

## Collision Detection

### AABB2D
```threadon
struct AABB2D:
    min: Vec2
    max: Vec2

aabb2d(min, max: Vec2) -> AABB2D
aabb2d_from_center(center, half_extents: Vec2) -> AABB2D
aabb2d_center(a: AABB2D) -> Vec2
aabb2d_size(a: AABB2D) -> Vec2
aabb2d_half_extents(a: AABB2D) -> Vec2
aabb2d_contains_point(a: AABB2D, p: Vec2) -> Bool
aabb2d_intersects(a, b: AABB2D) -> Bool
aabb2d_intersection(a, b: AABB2D) -> AABB2D
aabb2d_expand(a: AABB2D, amount: Float64) -> AABB2D
```

### Circle
```threadon
struct Circle:
    center: Vec2
    radius: Float64

circle(center: Vec2, radius: Float64) -> Circle
circle_contains_point(c: Circle, p: Vec2) -> Bool
circle_intersects_circle(a, b: Circle) -> Bool
circle_intersects_aabb(c: Circle, a: AABB2D) -> Bool
```

### Ray2D
```threadon
struct Ray2D:
    origin: Vec2
    direction: Vec2  # Normalized

ray2d(origin, dir: Vec2) -> Ray2D
ray2d_intersects_aabb(ray: Ray2D, aabb: AABB2D) -> (Bool, Float64)  # hit, t
ray2d_intersects_circle(ray: Ray2D, c: Circle) -> (Bool, Float64)
```

### Collision Info
```threadon
struct CollisionInfo:
    collided: Bool
    normal: Vec2
    depth: Float64
    point: Vec2

aabb2d_vs_aabb2d_collision(a, b: AABB2D) -> CollisionInfo
```

---

## Sprites & Rendering

```threadon
struct Color:
    r, g, b, a: Float64  # 0-1

color(r, g, b, a) -> Color
color_rgb(r, g, b) -> Color
color_hex(0xRRGGBB) -> Color
color_white/black/red/green/blue() -> Color

class Sprite:
    position: Vec2      # center, in window coordinates
    size: Vec2          # full width / height
    color: Color
    circle: Bool        # False = rectangle, True = circle (size.x = diameter)
    visible: Bool
    texture_id: Int32
    source_rect: AABB2D  # UV coords (0-1)
    pivot: Vec2          # 0-1
    flip_x, flip_y: Bool

    def __init__(position: Vec2, size: Vec2, color: Color, circle: Bool = False)

    def bounds() -> AABB2D
    def contains_point(point: Vec2) -> Bool
    def moved(delta: Vec2) -> Sprite
    def placed(position: Vec2) -> Sprite
    def resized(size: Vec2) -> Sprite
    def recolored(color: Color) -> Sprite
    def draw(window: Window) -> Window
    def draw_outline(window: Window, thickness: Float64 = 1.0) -> Window

sprite_new(texture_id: Int32, size: Vec2) -> Sprite
sprite_with_region(texture_id: Int32, uv_min, uv_max, size: Vec2) -> Sprite
sprite_rect(position: Vec2, size: Vec2, color: Color) -> Sprite
sprite_circle(position: Vec2, diameter: Float64, color: Color) -> Sprite
```

Example:

```threadon
player: Sprite = sprite_rect(Vec2(x=400.0, y=300.0), Vec2(x=40.0, y=80.0), color_green())
w = player.draw(w)
w = player.moved(Vec2(x=5.0, y=0.0)).draw(w)
```

---

## Animation

```threadon
struct AnimationFrame:
    sprite: Sprite
    duration: Float64

struct Animation:
    frames: [AnimationFrame; 64]
    frame_count: Int32
    loop: Bool

animation_new(frames: [AnimationFrame; 64], count: Int32, loop: Bool) -> Animation

struct Animator:
    animation: Animation
    current_frame: Int32
    elapsed: Float64
    playing: Bool
    speed: Float64

animator_new(anim: Animation) -> Animator
animator_update(animator: Animator, dt: Float64) -> Animator
animator_get_sprite(animator: Animator) -> Sprite
```

---

## Particle System

```threadon
struct ParticleEmitter:
    position: Vec2
    emission_rate: Float64  # particles/sec
    max_particles: Int32
    # Emission parameters:
    spawn_area: AABB2D
    initial_velocity_min, max: Vec2
    initial_acceleration: Vec2
    start_color, end_color: Color
    start_size, end_size: Float64
    life_min, life_max: Float64
    rotation_min, max: Float64
    angular_velocity_min, max: Float64
    active: Bool

particle_emitter_new(pos: Vec2, max_particles: Int32) -> ParticleEmitter
particle_emitter_update(emitter: ParticleEmitter, dt: Float64) -> ParticleEmitter
```

---

## Scenes

```threadon
struct Scene:
    name: String
    world: World
    camera: Camera2D
    time: GameTime
    input: InputState
    particle_emitters: [ParticleEmitter; 32]
    active: Bool

scene_new(name: String, vw, vh: Float64) -> Scene
scene_add_emitter(scene: Scene, emitter: ParticleEmitter) -> Scene
scene_update(scene: Scene, real_dt: Float64) -> Scene
scene_fixed_update(scene: Scene) -> Scene  # Override for fixed timestep logic
```

---

## Audio

```threadon
struct AudioClip:
    id: Int32
    length: Float64
    sample_rate: Int32
    channels: Int32

struct AudioSource:
    clip: AudioClip
    volume, pitch: Float64
    loop, playing: Bool
    position: Float64

audio_system_new() -> AudioSystem
audio_play(sys: AudioSystem, clip: AudioClip, vol, pitch: Float64, loop: Bool) -> (AudioSystem, Int32)
audio_stop(sys: AudioSystem, source_idx: Int32) -> AudioSystem
audio_set_master_volume(sys: AudioSystem, vol: Float64) -> AudioSystem
```

---

## Tilemap

```threadon
struct Tile:
    id: Int32
    solid: Bool

struct Tilemap:
    width, height: Int32
    tile_size: Float64

tilemap_new(w, h: Int32, tile_size: Float64) -> Tilemap
tilemap_set_tile(tm: Tilemap, x, y, id: Int32) -> Tilemap
tilemap_get_tile(tm: Tilemap, x, y: Int32) -> Int32
tilemap_add_tile_def(tm: Tilemap, tile: Tile) -> Tilemap
tilemap_is_solid(tm: Tilemap, x, y: Int32) -> Bool
tilemap_world_to_tile(tm: Tilemap, world: Vec2) -> (Int32, Int32)
tilemap_tile_to_world(tm: Tilemap, tx, ty: Int32) -> Vec2
```

---

## UI Helpers

```threadon
struct Rect:
    x, y, width, height: Float64

rect(x, y, w, h: Float64) -> Rect
rect_contains(r: Rect, p: Vec2) -> Bool
rect_intersects(a, b: Rect) -> Bool

struct UIState:
    hover_id, active_id: Int64
    mouse_pos: Vec2
    mouse_down, clicked: Bool

ui_new() -> UIState
ui_button(ui: UIState, id: Int64, r: Rect, mouse: Vec2, down: Bool) -> (UIState, Bool)
```

---

## Random Utilities

```threadon
rand_in_circle(radius: Float64) -> Vec2
rand_in_rect(r: Rect) -> Vec2
rand_on_circle(radius: Float64) -> Vec2
rand_in_triangle(a, b, c: Vec2) -> Vec2
rand_sign() -> Float64  # 1 or -1
rand_int_range(min, max: Int32) -> Int32
weighted_choice(weights: [Float64; 8], count: Int32) -> Int32
```

---

## Noise

```threadon
struct NoiseState:
    perm: [Int32; 512]

noise_new(seed: Int32) -> NoiseState
noise_2d(state: NoiseState, x, y: Float64) -> Float64  # [-1, 1]
noise_fbm(state: NoiseState, x, y: Float64, octaves: Int32, persistence, lacunarity: Float64) -> Float64
```

---

## Debug Drawing

```threadon
struct DebugDraw:
    lines, circles, aabbs with colors

debug_draw_new() -> DebugDraw
debug_draw_line(dd: DebugDraw, a, b: Vec2, c: Color) -> DebugDraw
debug_draw_circle(dd: DebugDraw, center: Vec2, radius: Float64, c: Color) -> DebugDraw
debug_draw_aabb(dd: DebugDraw, aabb: AABB2D, c: Color) -> DebugDraw
debug_draw_clear(dd: DebugDraw) -> DebugDraw
```

---

## Example: Complete Game Loop

```threadon
import threadgame
from threadgame import Vec2, Transform2D, Camera2D, GameTime, InputState, Key, MouseButton

def main() -> Int32
    # Initialize
    scene: threadgame.Scene = threadgame.scene_new("Platformer", 1280.0, 720.0)
    
    # Create player entity
    scene.world, player = threadgame.world_create_entity(scene.world)
    player_transform: Transform2D = threadgame.transform2d_identity()
    player_vel: Vec2 = Vec2(x=0.0, y=0.0)
    grounded: Bool = false
    
    # Create particle emitter for dust
    dust: threadgame.ParticleEmitter = threadgame.particle_emitter_new(Vec2(x=0.0, y=0.0), 50)
    dust.emission_rate = 20.0
    dust.initial_velocity_min = Vec2(x=-50.0, y=-100.0)
    dust.initial_velocity_max = Vec2(x=50.0, y=0.0)
    dust.start_color = threadgame.color(1.0, 0.8, 0.4, 0.8)
    dust.end_color = threadgame.color(1.0, 0.5, 0.2, 0.0)
    dust.life_min = 0.2
    dust.life_max = 0.5
    scene = threadgame.scene_add_emitter(scene, dust)
    
    # Game loop
    while true:
        dt: Float64 = platform_get_delta_time()
        
        # Update scene (handles time, input, particles)
        scene = threadgame.scene_update(scene, dt)
        
        # Input
        if threadgame.input_key_pressed(scene.input, Key.Escape):
            break
        
        move: Float64 = 0.0
        if threadgame.input_key_down(scene.input, Key.A) or threadgame.input_key_down(scene.input, Key.Left):
            move -= 1.0
        if threadgame.input_key_down(scene.input, Key.D) or threadgame.input_key_down(scene.input, Key.Right):
            move += 1.0
        
        # Physics
        player_vel.x = move * 300.0
        player_vel.y -= 800.0 * dt  # Gravity
        
        # Simple ground check
        if player_transform.position.y <= 100.0:
            player_transform.position.y = 100.0
            player_vel.y = 0.0
            grounded = true
            if move != 0.0:
                dust.position = player_transform.position
                dust.active = true
        else:
            grounded = false
            dust.active = false
        
        player_transform.position.x += player_vel.x * dt
        player_transform.position.y += player_vel.y * dt
        
        # Camera follow
        scene.camera.transform.position = threadgame.transform2d_lerp(
            scene.camera.transform,
            threadgame.transform2d(player_transform.position, 0.0, Vec2(x=1.0, y=1.0)),
            0.1
        ).position
        
        # Render
        platform_begin_frame()
        platform_draw_sprite(player_sprite, player_transform, scene.camera)
        platform_draw_particles(scene.particle_emitters, scene.camera)
        platform_end_frame()
    
    return 0
```

---

## Running Tests

```bash
python3 -m threadon --run-tests compiler/stdlib/threadgame/test.th
```

---

## License

MIT License - Same as Threadon project.