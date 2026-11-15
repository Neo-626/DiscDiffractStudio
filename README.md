# Disc Diffraction Studio

**English** | [简体中文](README.zh-CN.md)

A Windows tool for burning diffraction pictures onto the data side of ordinary DVD-R discs: stereo pictures you see in
depth, short animations that play as you turn or tilt the disc, two-frame flips, single pictures and (experimental)
color pictures. It reads the disc geometry from a [DiscImageStudio](https://github.com/JiaFeiMiao-K-Cat/DiscImageStudio)
(DIS) calibration, chooses the data of every sector so that the recorded marks form gratings with chosen periods, and
burns the disc with the burner built into Windows.

Supported media: new, blank, single-layer DVD-R (4.7 GB) only.

| Effect | Frames | How you look at it |
|---|---|---|
| Stereo | 2 (left eye, right eye), or one photo with estimated depth | Turn the disc slowly left and right; each eye sees its own picture |
| B&W animation | 2 to 8 | Turn left and right (the frames pass by) or tilt the disc |
| B&W flip (two frames) | 2 | Tilt the disc; the picture switches |
| Color flip (experimental) | 2 | Tilt the disc; the picture switches, both in color |
| Single picture | 1 | Tilt or turn |
| Color animation (experimental) | 2 to 6 (2 to 9 with the wide carrier range) | Turn left and right |

## Demo

Recorded from a burned DVD-R, showing how the diffraction images change as the disc is turned or tilted. Source images are shown alongside the disc for comparison.

https://github.com/user-attachments/assets/20331b4f-6c16-4b63-b71e-eea4fb4867dc

## How it works

The data of a DVD-R is burned along one spiral track as a row of marks (the burned "pits") and spaces ("lands").
When the marks repeat at a fixed spacing, that stretch of track is a diffraction grating: under white light it sends
each color in its own direction, and the spacing, the period, decides which color goes where. Write several periods
interleaved on the same spot and you see a different picture from each direction. The two eyes look from different
directions, so they see different pictures: stereo. Turn the disc and the picture you see changes: animation.

![The lamp, the disc and the two eyes](docs/figures/en/1-overview.svg)

Seen from above: two gratings with different periods, A and B, are interleaved where the picture at 12 o'clock is.
From the direction of the left eye, A sends green while B sends 367 nm, ultraviolet; from the direction of the right
eye, B sends green while A sends 826 nm, infrared. So the left eye sees only the picture written with A, and the right
eye only the one written with B. The three parts below explain how a period is written, how the period decides where
the light goes, and how several pictures share one area.

### 1. Periods: from bytes to marks and spaces

The burner writes along the track in channel bits of length **T = 0.1333 µm**. DVD's EFMPlus modulation turns every byte
into a 16-bit code word, and every 1 in it switches between mark and space; the distance between two 1s is the length
of one mark or space, 3T to 11T. Before writing a sector, the program undoes the burner's scrambling so that the byte
reaching the modulator is exactly the one it chose (DIS's encoder does the same for its pictures). Write one byte over
and over and its code word repeats, so the marks repeat with a fixed period Λ:

![Bytes, code words and marks](docs/figures/en/2-bytes.svg)

| Carrier | Written as | Period Λ | Shows 550 nm (green) at u = |
|---|---|---|---|
| 0x92 | one byte repeated | 16T = 2.133 µm | 0.258 |
| 0xB9 | one byte repeated | 10.67T = 1.422 µm | 0.387 |
| 0x66 | one byte repeated | 8T = 1.067 µm | 0.516 |
| 0xA5 ("off") | one byte repeated | 6.4T = 0.853 µm | 0.645: in a direction no eye is in, so it looks dark |
| String carriers | 91-byte strings whose marks and spaces (3T–11T) average the period, e.g. mostly 7T runs for 13.93T | any period from 8T to 17.24T (1.07–2.30 µm) | 0.24–0.52 |

A single byte gives only a few periods; the string carriers fill in the ones between. They are searched once and kept
in `data/string_carriers.json`. The number u is explained next.

### 2. The grating formula: sending a color to a direction

The figure is a side view in the plane containing the track direction and the surface normal (the direction
perpendicular to the disc). Corresponding points A and B of two neighboring periods are one grating period Λ apart.
Let **$\Delta s$ be the optical path difference** between the two routes from lamp to eye, taking the route through A
minus the route through B. Here we use the parallel-ray approximation in air.

![The path difference of two neighboring periods](docs/figures/en/3-grating.svg)

The two red segments show the differences on the two legs of the journey. On the incoming leg, the ray through A
travels $AC$ further. On the outgoing leg, the ray through B travels $BD$ further. The total difference is therefore
$\Delta s=AC-BD$.

The angles $\theta_l$ and $\theta_e$ are measured from the surface normal toward the lamp and the eye, respectively.
They are signed: the right side of the normal is positive in this figure, so $\theta_l>0$ and $\theta_e<0$.
The red segments have lengths $AC=\Lambda\sin\theta_l$ and $BD=\Lambda\sin|\theta_e|$.

When the path difference equals one wavelength $\lambda$, the light from successive periods adds in phase,
giving the first-order diffraction shown in the figure. This is equation (1) in the diagram:

$$
\Delta s=AC-BD=\Lambda(\sin\theta_l-\sin|\theta_e|)=\lambda.
\qquad(1)
$$

The program calculates the same geometry using vectors. **l** and **e** are unit vectors from the spot toward the
lamp and the eye, **t** is the unit tangent along the track, and u is the component of **l** + **e** along the track:

$$
u=(\mathbf{l}+\mathbf{e})\cdot\mathbf{t},
\qquad
\Delta s=\Lambda u=\lambda.
\qquad(2)
$$

With lamp and eye in the plane of the figure, the two forms are related by:

$$
u=\sin\theta_l+\sin\theta_e
=\sin\theta_l-\sin|\theta_e|
=\frac{\Delta s}{\Lambda}.
\qquad(3)
$$

The positions of lamp, eye and spot fix u. So **to send a wavelength λ to an eye at u, write
the period Λ = λ / u**. For green (550 nm) at u = 0.258 that is Λ = 2.133 µm = 16T: the byte 0x92.

Only the component along the track matters. Neighboring turns are not in step (a turn is not a whole number of periods
long), so across the tracks the light fans out, and a picture is seen over a wide range in that direction.

Two eyes 65 mm apart, 50 cm from the disc, differ by about 0.13 in u: the left eye at u = 0.258 and the right eye at
u = 0.387, which matches 0x92 and 0xB9. Turning the disc moves u for both eyes, so a set of periods between 16T and 8T,
evenly spaced in u, is an animation: each frame has its own period, and the frames light up one after another as the
disc turns. Turned left and right, the two eyes are a few frames apart (4 of 8 at 50 cm), so an animation of a turning
object is also seen in depth. Color uses six carriers from 16T to 8T (each 2<sup>1/5</sup> shorter than the last);
each eye sees three neighboring ones as red, green and blue (the left eye at u = 0.288 sees carriers 1–3 at 614, 535
and 466 nm).

u also changes across one picture, because the eye looks at its two edges from slightly different directions. The
program therefore adjusts the period along every turn inside a picture in steps of 0.5%, so the whole picture shows
the same color at the viewing distance it was designed for. Whether a picture is seen by turning or by tilting depends
on how its track runs once the disc is turned so that its arrow points at you: a track running left and right (arrow
toward or away from the center) changes u when the disc turns left and right; a track running up and down (arrow
along the circle) changes it when the disc tilts.

### 3. Stereo and animation: sharing out the turns

Several pictures (the two eyes, the frames of an animation, the carriers of a color picture) lie on the same area. The
turns of the spiral are about 0.74 µm apart, so a picture cell of 0.05 mm holds about 67 turns. The program hands the
turns out in rotation: **turn n belongs to picture n mod N**. Stereo alternates every turn; an 8-frame animation goes
round every eight turns.

![How the turns of one cell are shared](docs/figures/en/4-tracks.svg)

A turn carries its picture's carrier where that picture is light, and the "off" byte 0xA5 where it is dark. How bright
a cell is depends on how many of the picture's turns in it are lit: each turn has a threshold, the thresholds are taken
in bit-reversed order (so the lit turns of a dim cell are spread evenly), and a 4 × 4 ordered dither across cells fills
in the steps between. Every picture keeps the full cell resolution, and a lit turn stays lit across neighboring cells,
so the data switches far less often than in a checkerboard of cells (the arrangement other DVD picture tools use). A
color picture hands out the turns unequally (3, 3, 7, 4, 5 and 10 of every 32 for its six carriers) to balance the white.

## Material and effects

Not every material makes a good picture. A picture on the disc is about 24 mm across, and its views are told apart by
direction, so the material has to fit. Choose the effect with this table:

| Effect | Good material | Poor material |
|---|---|---|
| Stereo | Two photos of a still object taken a few centimeters apart, left and right; a video in which the camera slowly circles the object (two of its frames); one photo with a clear subject and clear depth (the program estimates the depth) | Two nearly identical pictures (no depth); pictures that differ too much (tiring, blurred); flat things (text, screenshots, drawings) |
| B&W animation, seen by turning | A video in which the camera circles a still object at an even speed, e.g. an object on a turntable or a game camera orbiting a character. The two eyes see neighboring frames, so the animation is also seen in depth | A fixed camera with a moving person: the two eyes see different moments, which looks wrong. Use the next row for such clips |
| B&W animation, seen by tilting | A fixed camera and a subject doing one short action (a wave, a turn of the head), 2 to 8 frames | Large movements where neighboring frames differ a lot (the picture jumps as you tilt) |
| B&W flip (two frames) | Two clearly different pictures, e.g. pattern A and pattern B, eyes open and closed | Two pictures that differ only a little (the switch is hard to see) |
| Color flip (experimental) | Two vivid pictures that differ only in part, e.g. eyes open and closed | Pale colors; uses where the colors must stay right all through the tilt (they are right only near two tilts; in between they change and the two pictures overlap for a moment) |
| Single picture | Any clear, bright, high-contrast picture | Very dark pictures or large black areas (nothing shows once burned) |
| Color animation (experimental) | Vivid colors and almost no movement; neighboring frames very close | Much movement (the three colors do not line up: color fringes); pale colors |

**A little color in a gray picture.** B&W flip and two-frame B&W animation are gray on the disc. If the second picture is gray
except for a small part (say, only the eyes keep their color), the program tints that part in the picture's own colors
by itself; no mask is needed. To make such material, desaturate everything else in a photo editor. Only the second
picture can be tinted (the carrier of the first picture, and of a single picture, cannot make red), so put the colored
picture second. The tinted colors are right only near one tilt (about ±0.5°).

Whatever the effect, the material should be:

- **Bright enough.** Brightness on the disc is absolute: dark material burns dark, and a large black background shows
  nothing. Use **Auto brighten** on dark material, or crop off black borders.
- **Steady.** Hand-held shake of more than about 0.15 mm on the disc causes ghosting, and the program does not
  stabilize. Shoot video on a tripod or a turntable.
- **Even in motion and light.** A camera that speeds up and slows down, or exposure that changes, turns into jumps and
  flicker on the disc. Lock the exposure when shooting.
- **Large in the frame.** Small text and fine detail do not show on a picture 24 mm across.

Once the material is placed, the program checks these points and says in the Hints what is wrong and how to fix it.

## Usage guide

Follow these eight steps to make a disc. Red boxes and numbers mark the controls in the order you use them.

### 1. Download the application and prepare the discs and drive

- Open the latest version under [Releases](../../releases) and download `DiscDiffractStudio-v0.9.5-win-x64.zip`.
- Extract the whole archive into a folder and run `DiscDiffractStudio.exe`. Keep the `engine` folder and the other files
  next to it. Nothing else needs to be installed (no Python, no .NET).
- At the first start, select **English** and click **Continue**. The application remembers your choice; switch
  languages through **Help → Language…** (it takes effect the next time the program starts).
- Prepare a DVD-R writer, discs for calibration, and new blank single-layer DVD-Rs for your designs. Use the same disc
  model for calibration and for the final burns. A small bright white lamp (a single-LED flashlight) is best for
  looking at the finished disc.

### 2. Calibrate the disc geometry in DIS and import the saved project

Geometry calibration determines which data position on the disc corresponds to each picture position. Do it in
DiscImageStudio (DIS) first.

- Follow the calibration tutorial of [DIS](https://github.com/JiaFeiMiao-K-Cat/DiscImageStudio): establish the
  initial geometry, then do the boundary and fine calibration.
- Apply the final calibration values to a DVD drawing project in DIS and press Ctrl+S. This saves a `.discproj`
  file, for example `MyDVDCalibration.discproj` (default folder: Documents → DiscImageStudio Projects).
- Start Disc Diffraction Studio. In the start window, click **Select DIS calibration project (.discproj)…** (1)
  and choose that file.
- Check the six numbers read from it (2), tick the confirmation (3) and click **Apply calibration and start
  designing** (4).

![The DIS calibration window](docs/guide/en/1-calibration.png)

The inner and outer radius define the writable ring, the sector count the data capacity, and the three track-pitch
coefficients how the spiral's spacing changes across the disc. The numbers are saved in your project, so later you
simply click **Open an existing project…** in this window. To use another calibration, choose **File → DIS
calibration…** (it can be undone with Ctrl+Z). With a wrong calibration the burned pictures come out turned and sheared.

### 3. Import material

- Click **Import material…** (1) and choose pictures, a video, an animated image (GIF), or several pictures that
  form the frames of one animation; or drag the files into the window. They appear on the **Materials** shelf (2)
  with a thumbnail, the frame count and the size.
- Drag a material onto the disc where you want it, or double-click it (it goes to a free 12, 3, 6 or 9 o'clock
  position). The **Place on disc** window opens.

![Import material and the Materials shelf](docs/guide/en/2-import.png)

### 4. Place it on the disc: position, effect and frames

![The Place on disc window](docs/guide/en/3-place.png)

| | Control | How to use it |
|---|---|---|
| 1 | Position | Where you dropped it, or 12, 3, 6 or 9 o'clock (24 × 24 mm, 43 mm from the center is the tried layout). |
| 2 | Effect | Stereo, B&W animation, Color animation (experimental), B&W flip (two frames), Color flip (experimental), Single picture; what each suits is in "Material and effects" above. With a single photo, Stereo estimates its depth and makes the two eye pictures (choose Depth and Viewing distance here). The sentence under it says how the picture will sit and how to look at it; the program turns the viewing arrow to what the effect needs. |
| 3 | Frames | How many frames, and the first and last frame of the material; they are taken evenly in between. |
| 4 | Frame strip | The frames that will be used. |
| 5 | Choose frames… | Pick the frames one by one (next step). |
| 6 | Picture orientation | As is, 90° clockwise, 180°, 90° counterclockwise: for a screen recording saved sideways. Remembered per material. |
| 7 | Place on disc | Makes the object. Everything can be changed later in the properties, and undone with Ctrl+Z. |

The options without a number in the screenshot:

| Option | What it does |
|---|---|
| Convergence | Shifts the frames so that the part you most want to see sharply sits in the same place in every frame; that part is the sharpest. **None**: the frames as they are. **Auto: top / middle / bottom fixed**: the program measures how the top (or middle, or bottom) of the picture moves between frames and shifts the frames back so that part stays put; it lies on the disc surface, things in front of it float out and things behind it sink in. **Auto: whole picture**: the whole picture as well aligned as possible. **Fixed shift per frame**: you enter how many mm each frame moves past the previous one (positive to the right); the mm value counts only for this choice. For a video circling an object, Auto is usually right. |
| Mask edges | Shifting the frames uncovers a strip at the edge; ticked, that strip is masked. |
| Depth | Only for stereo from one photo: the total front-to-back depth of the picture in mm. A larger number gives more depth; too large and the edges of near objects smear. |
| Viewing distance | How far your eyes are from the disc when you look at it; the picture is designed for it (default 50 cm; B&W animation 20 to 150 cm, stereo about 26 to 150 cm). At another distance the two eyes are a different number of frames apart. |
| Carrier range | In the properties, for B&W animation and Color animation only. **Standard** is the range of periods tried on real discs. **Wide** (experimental) spreads the frames' periods further apart: less crosstalk between neighboring frames and a sharper picture, but less depth, and the frames at both ends may be dark or show ghosting. |

### 5. Choose frames (optional)

**Choose frames…** opens the frame picker: the material plays at the top, the timeline (1) marks the chosen frames,
and below it is every frame as a thumbnail (2).

![The frame picker](docs/guide/en/4-frames.png)

- **Play** (3) and pause, or step with the arrow keys; click thumbnails (or press Space) to choose or drop frames.
- **Spread evenly** (4) re-picks evenly between the first and the last chosen frame; **Play selected frames only** (5)
  shows the result like a flip book.
- Click **Use these frames** (6). If you later change the effect, the picker opens again with your frames already chosen.

### 6. Arrange the pictures on the disc

![Arranging on the disc](docs/guide/en/5-arrange.png)

- Click a picture (1) or its name in the object list (2). Drag it to move it (it snaps to 12, 3, 6 and 9 o'clock;
  hold Alt to stop snapping), drag a corner to resize it (Shift: free aspect ratio), double-click it to crop.
- The blue arrow is the viewing direction: it points from the picture toward the viewer, and the bottom of the
  picture faces it. Drag it, or use the buttons **Upright / Toward center / Away from center / Along the circle** (3).
  The small round button next to the arrow turns the picture 90° under the arrow.
- The effect can be changed here too (in the Effect section further down): the frame picker opens first, and the
  arrow turns to what the new effect needs.
- Keep what matters inside the writable ring; a dashed frame means part of the picture lies outside it.

### 7. Check the hints and the diffraction preview, adjust

![Hints](docs/guide/en/6-hints.png)

![Adjustments and the diffraction preview](docs/guide/en/6-properties.png)

| | Part | What it does |
|---|---|---|
| 1 | Hints | Up to five lines, most important first: red must be fixed, orange affects the result, gray is minor. A button at the end fixes it (for example **Auto brighten** or **Auto convergence**); without a button, what to do is in brackets after the title, e.g. "The picture's edges look bluish (make it smaller or move it toward an o'clock position)". Click a line for the details. The material check looks at brightness, shake, uneven camera motion and how much neighboring frames differ. |
| 2 | Adjustments | Exposure, contrast, highlights, shadows, whites and blacks, temperature and tint, vibrance and saturation, a tone curve and per-color adjustments, and Brightness. The disc view follows a slider at once; double-click a slider to reset it. **Auto brighten** brings a dark material to the brightness the check asks for. |
| 3 | Diffraction preview | What the left and the right eye see, from the viewing model (not a photo of a real disc). Drag **Turn** and **Tilt** to see what happens as you move the disc. Its brightness is absolute: a dark material looks dark here as on the disc. |

Save with Ctrl+S (a `.ddstudio.json` file next to its `assets`). Ctrl+Z / Ctrl+Y undo and redo every change.

### 8. Burn the disc and look at it

![The Burn disc window](docs/guide/en/7-burn.png)

- Insert a new blank single-layer DVD-R and click **Burn disc…** in the toolbar.
- Check the calibration stored in the project (1) and the ISO location (2) (next to the project by default; allow
  about 5 GB of free space).
- Tick **I confirm burning this disc now** (3) and click **Burn disc** (4). The program saves the project, generates
  the ISO and spot-checks it, checks the drive and the disc, asks once more, burns once at 4× (about 17 minutes) and
  reads the disc back to compare. A failed burn is never retried by itself; while it burns, the window cannot be closed.
- **Generate ISO** (5) makes only the image (it shows its SHA-256 fingerprint); **Check drive** (6) only reads the
  drive, the disc and the image. Next to the ISO you find a layout note (what is on the disc and how to look at
  each picture), the check report and the burn log.

To look at the disc, turn it in its own plane until a picture's arrow points at you. Pictures whose arrow points
toward or away from the center are seen by turning the disc slowly left and right, with the lamp to the right of
your line of sight at about the height of the center; pictures whose arrow runs along the circle are seen by
tilting the disc, with the lamp above your line of sight. A small, bright lamp about a meter away works best; a
large or diffuse light blurs the pictures.

| File | What it is |
|---|---|
| `.discproj` | A DVD drawing project saved by DIS. Its geometry calibration is imported when you start a design. |
| `.ddstudio.json` | A project of this application, with its `assets` folder. |
| `.iso` | The DVD data image, ready to be written to a disc. |

**Help → User guide** (or `UserGuide.html` in the package) explains every control.

## What has been tried

- Other disc brands and burners have not been compared; a disc you did not calibrate gives turned and sheared pictures.

## Vibe coding

This project was created entirely by AI.

## Build from source

You need Windows x64, Python 3.13 and the .NET 10 SDK.

```bat
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python scripts\fetch_models.py
.venv\Scripts\python scripts\build_engine.py --check
powershell -ExecutionPolicy Bypass -File desktop\build.ps1 publish
```

The built program is `dist\DiscDiffractStudio\DiscDiffractStudio.exe`.

## License and attribution

The application code is licensed under the GNU General Public License v3.0 or later ([LICENSE](LICENSE)). It builds on
[DiscImageStudio](https://github.com/JiaFeiMiao-K-Cat/DiscImageStudio) (EFMPlus encoding, burning and calibration).
Upstream work and the
third-party licenses the release carries are listed in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

This program writes discs. It comes without any warranty (see the license): use blank discs, check the calibration,
and keep your own copies of anything that matters.
