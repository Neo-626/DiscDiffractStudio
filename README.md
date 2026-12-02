# Disc Diffraction Studio

**English** | [简体中文](README.zh-CN.md)

Disc Diffraction Studio is a Windows app that burns diffraction pictures onto the data side of ordinary DVD-R discs:
stereo pictures you see in depth, short animations that play as you turn or tilt the disc, two-frame flips, 3D models
that rotate as you turn the disc, still pictures, and (experimental) color pictures. It reads the disc geometry from a
[DiscImageStudio](https://github.com/JiaFeiMiao-K-Cat/DiscImageStudio) (DIS) calibration, chooses the data in every
sector so that the burned marks form gratings with the periods it needs, and burns the disc with the burner built into
Windows.

Supported media: new, blank, single-layer DVD-R (4.7 GB) only. 3D models and some writing options require an NVIDIA
graphics card; see [Graphics card (CUDA) and model downloads](#graphics-card-cuda-and-model-downloads).

| Effect | Frames | How to view it |
|---|---|---|
| Stereo | 2 (left eye, right eye), or one photo with estimated depth (2 to 255 views) | Turn the disc slowly left and right; each eye sees its own picture |
| B&W animation | 2 to 255 | Turn the disc left and right (the frames play in turn) or tilt it |
| Floating figure | One picture of a figure in front of a background, split into figure and background; 2 to 255 frames (8 by default) | Turn left and right: the figure stays put while the background slides behind it |
| B&W flip (two frames) | 2 | Tilt the disc to switch between the two pictures |
| Single picture | 1 | Tilt or turn |
| 3D model | Views of a `.glb` model along an arc | Turn left and right (tilt instead if the model is laid down); the model rotates in front of you |
| Color animation (experimental) | 2 to 6 (2 to 9 with the wide carrier range) | Turn left and right |
| Color flip (experimental) | 2 | Tilt the disc to switch between the two pictures, both in color |

## Demo

Recorded from a burned DVD-R, showing how the diffraction images change as the disc is turned or tilted. Source images are shown alongside the disc for comparison.

https://github.com/user-attachments/assets/dea98fa6-c591-4fb2-952d-a93a5536e05d

## How it works

A DVD-R stores its data along a single spiral track as a sequence of marks (the burned "pits") and spaces ("lands").
Where the marks repeat at a fixed spacing, that stretch of track acts as a diffraction grating: under white light it
sends each color in a different direction, and the spacing (the period) determines which color goes where. Interleave
several periods in the same spot and you see a different picture from each direction. Your two eyes look from
slightly different directions, so each one sees a different picture; that is stereo. Turn the disc and the picture
changes; that is animation.

![The lamp, the disc and the two eyes](docs/figures/en/1-overview.svg)

Viewed from above: two gratings with different periods, A and B, are interleaved in the picture at 12 o'clock. Toward
the left eye, A sends green while B sends 367 nm (ultraviolet); toward the right eye, B sends green while A sends
826 nm (infrared). So the left eye sees only the picture written with A, and the right eye only the one written with B.
The three sections below explain how a period is written, how the period decides where the light goes, and how several
pictures share one area.

### 1. Periods: from bytes to marks and spaces

The burner writes along the track in channel bits of length **T = 0.1333 µm**. DVD's EFMPlus modulation turns each byte
into a 16-bit code word, and every 1 in the code word toggles between mark and space; the distance between two 1s is
the length of one mark or space, from 3T to 11T. Before writing a sector, the program reverses the burner's scrambling
so that the byte reaching the modulator is exactly the one it chose (DIS's encoder does the same for its images). Write
the same byte over and over and its code word repeats, so the marks repeat with a fixed period Λ:

![Bytes, code words and marks](docs/figures/en/2-bytes.svg)

| Carrier | Written as | Period Λ | Shows 550 nm (green) at u = |
|---|---|---|---|
| 0x92 | one byte, repeated | 16T = 2.133 µm | 0.258 |
| 0xB9 | one byte, repeated | 10.67T = 1.422 µm | 0.387 |
| 0x66 | one byte, repeated | 8T = 1.067 µm | 0.516 |
| 0xA5 ("off") | one byte, repeated | 6.4T = 0.853 µm | 0.645: a direction no eye looks from, so it appears dark |
| String carriers | 91-byte strings whose marks and spaces (3T–11T) average out to the target period, e.g. mostly 7T runs for 13.93T | any period from 8T to 17.24T (1.07–2.30 µm) | 0.24–0.52 |

A single repeated byte gives only a few periods; the string carriers fill in the gaps between them. They are found once
by a search and stored in `data/string_carriers.json`. The quantity u is explained in the next section.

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

The positions of the lamp, the eye and the spot determine u. So **to send wavelength λ to an eye at u, write the
period Λ = λ / u**. For green (550 nm) at u = 0.258, that is Λ = 2.133 µm = 16T, i.e. the byte 0x92.

Only the component along the track matters. Neighboring turns of the spiral are not in phase with each other (one turn
is not a whole number of periods long), so across the track the light spreads out, and each picture can be seen over a
wide range of angles in that direction.

For two eyes 65 mm apart at 50 cm from the disc, u differs by about 0.13: the left eye is at u = 0.258 and the right
eye at u = 0.387, matching 0x92 and 0xB9. Turning the disc shifts u for both eyes, so a set of periods between 16T and
8T, evenly spaced in u, makes an animation: each frame has its own period, and the frames light up one after another as
the disc turns. When you turn the disc left and right, your two eyes are a few frames apart (4 of 8 at 50 cm), so an
animation of a rotating object is also seen in depth. Color uses six carriers from 16T to 8T (each 2<sup>1/5</sup>
times shorter than the previous one); each eye sees three neighboring carriers as red, green and blue (the left eye at
u = 0.288 sees carriers 1–3 at 614, 535 and 466 nm).

u also varies across a single picture, because the eye sees its two edges from slightly different directions. The
program therefore adjusts the period along every turn within a picture in 0.5% steps, so that the whole picture shows
the same color at the viewing distance it was designed for. Whether a picture is viewed by turning or by tilting
depends on the direction of its track once the disc is rotated so that the picture's arrow points at you: if the track
runs left and right (arrow pointing toward or away from the center), u changes when you turn the disc left and right;
if it runs up and down (arrow along the circle), u changes when you tilt the disc.

### 3. Stereo and animation: sharing the turns

Several pictures (the two eyes' pictures, the frames of an animation, the carriers of a color picture) occupy the same
area. The turns of the spiral are about 0.74 µm apart, so a 0.025 mm picture cell holds about 34 turns. The program
assigns the turns in rotation: **turn n belongs to picture n mod N**. Stereo alternates from one turn to the next; an
8-frame animation cycles every eight turns.

![How the turns of one cell are shared](docs/figures/en/4-tracks.svg)

A turn carries its picture's carrier where that picture is bright, and the "off" byte 0xA5 where it is dark. A cell's
brightness depends on how many of the picture's turns in it are lit: each turn has a threshold, the thresholds are
assigned in bit-reversed order (so the lit turns of a dim cell are spread evenly), and a 4 × 4 ordered dither across
cells fills in the intermediate levels. Every picture keeps the full cell resolution, and a lit turn stays lit across
neighboring cells, so the data switches far less often than with a checkerboard of cells (the layout other DVD picture
tools use). A color picture assigns the turns unequally (3, 3, 7, 4, 5 and 10 of every 32 for its six carriers) to
balance the white.

Because neighboring turns belong to different pictures, areas where one picture is bright and another is dark show fine
horizontal stripes. With an NVIDIA graphics card you can use stripe-free writing (next section) instead.

## Holography

### Binary hologram

A hologram records not the image itself but the interference fringes of light. Think of a 3D model as a cloud of
glowing points: with the lamp shining on the disc, each point needs the track to send light in the direction that
appears to come from that point, which is a grating whose period changes continuously along the track. Summing the
fringes required by all the points of the model gives how strongly each stretch of track should reflect. Because each
point is computed at its own depth, every part of the model stays in place in front of or behind the disc as you turn
it: you see the whole model in depth.

A DVD-R can only record marks and spaces, so the fringes must be binary, and the length of each mark and space is set
by the bytes written (through EFMPlus) and lies between 3T and 11T. The program therefore does not draw the fringes
directly. Instead, on the graphics card it searches each sync frame (91 bytes) for the byte sequence, among those the
burner is guaranteed to write as planned, whose marks come closest to the target fringes (a Viterbi search), and
writes that.

Because neighboring turns are not in phase, the hologram works only along the track: turning the disc left and right
shows different sides of the model (horizontal parallax), but there is no vertical parallax. The range of angles the
two eyes can see is set by the range of carrier periods; the program scales the model's rotation to the span of the
chosen arc, so a small turn of the disc rotates the model through a larger angle.

### Grating mosaic and stripe-free writing

A 3D model can also be written as a **grating mosaic**, which works like a B&W animation: each view along the arc is
rendered as a picture and written to the disc like the frames of an animation. The two eyes see neighboring views, so
the model is seen in depth here too, with the same depth as a binary hologram and slightly sharper.

Stripe-free writing applies the same byte search to ordinary pictures: instead of one picture per turn, every stretch
of track carries the gratings of all the pictures at once, each sending light to its own eye position. This removes the
horizontal stripes and reduces ghosting between neighboring frames. It is used for stereo, B&W animation, Floating
figure and B&W flip (up to 64 frames), viewed by turning or tilting; it also compensates for how the colors in white
light mix, giving a sharper picture.

### References

This part builds on ideas shared on X by RED_SIM and Hans Chiu (@chiu_hans) about their DVD diffraction holograms, and
on the method described in:

- Yuji Sakamoto, Morito Morishima, Akira Usui. "Computer Generated Holograms on a CD-R Disk." *Proc. SPIE* 5290,
  Practical Holography XVIII: Materials and Applications, pp. 42–49 (2004).

## Choosing media and effects

Not every image makes a good picture on the disc. A picture is about 24 mm across, and its views are separated by
direction, so the source has to suit the effect. Use this table to choose:

| Effect | Works well | Works poorly |
|---|---|---|
| Stereo | Two photos of a still object taken a few centimeters apart, side by side; a video in which the camera slowly circles the object (two of its frames); a single photo with a clear subject and clear depth (the program estimates the depth) | Two nearly identical pictures (no depth); pictures that differ too much (tiring and blurry); flat subjects (text, screenshots, drawings) |
| B&W animation, viewed by turning | A video in which the camera circles a still object at a steady speed, e.g. an object on a turntable or a game camera orbiting a character. The two eyes see neighboring frames, so the animation is also seen in depth | A fixed camera filming a moving person: the two eyes see different moments, which looks wrong. Use the next row for such clips |
| B&W animation, viewed by tilting | A fixed camera and a subject doing one short action (a wave, a turn of the head) | Large movements where neighboring frames differ a lot (the picture jumps as you tilt) |
| Floating figure | A single picture with a distinct figure in front of a background: an illustration, a game screenshot or a photo | A figure whose colors and brightness are very close to the background (hard to separate); an almost empty background (little to see moving) |
| B&W flip (two frames) | Two clearly different pictures, e.g. pattern A and pattern B, or eyes open and closed | Two pictures that differ only slightly (the switch is hard to see) |
| Single picture | Any sharp, bright, high-contrast picture | Very dark pictures or large black areas (nothing shows once burned) |
| 3D model | See [3D models](#3d-models) | |
| Color animation (experimental) | Vivid colors and almost no motion; neighboring frames nearly identical | Lots of motion (the three colors don't line up, giving color fringes); pale colors |
| Color flip (experimental) | Two vivid pictures that differ only in part, e.g. eyes open and closed | Pale colors; uses where the colors must stay correct throughout the tilt (they are correct only near two tilt angles; in between they shift and the two pictures briefly overlap) |

**A touch of color in a gray picture.** B&W flip and two-frame B&W animation appear gray on the disc. If the second
picture is gray except for a small area (say, only the eyes keep their color), the program automatically tints that
area in the picture's own colors; no mask is needed. To prepare such an image, desaturate everything else in a photo
editor. Only the second picture can be tinted (the carrier of the first picture, and of a single picture, cannot
produce red), so put the colored picture second. The tint is correct only near one tilt angle (about ±0.5°).

Whatever the effect, your source should be:

- **Bright enough.** Brightness on the disc is absolute: dark images burn dark, and a large black background shows
  nothing. Use **Auto brighten** on dark media, or crop away black borders.
- **Steady.** Hand-held shake of more than about 0.15 mm on the disc causes ghosting, and the program does not
  stabilize footage. Shoot video on a tripod or a turntable.
- **Smooth in motion and lighting.** A camera that speeds up and slows down, or exposure that changes, shows up as
  jumps and flicker on the disc. Lock the exposure when shooting.
- **Large in the frame.** Small text and fine detail do not show in a picture 24 mm across.
- **Sharp.** What goes onto the disc is taken from the original file (up to 4096 pixels on the long side) at a cell size
  of 0.025 mm; the sharper the source, the finer the picture on the disc.

Once you place the media, the program checks these points and lists any problems, with fixes, under Hints.

## Usage guide

Follow these eight steps to make a disc. Red boxes and numbers mark the controls in the order you use them.

### 1. Download the app and prepare discs and a drive

- Open the latest version under [Releases](../../releases) and download `DiscDiffractStudio-v1.0.1-win-x64.zip`.
- Extract the entire archive to a folder and run `DiscDiffractStudio.exe`. Keep the `engine` folder and the other files
  alongside it. Nothing else needs to be installed (no Python or .NET). The models for cutting out figures and
  estimating depth are not included; the program downloads them the first time they are needed (see
  [Graphics card (CUDA) and model downloads](#graphics-card-cuda-and-model-downloads)).
- On first launch, select **English** and click **Continue**. The app remembers your choice; to switch languages, use
  **Help → Language…** (the change takes effect the next time you start the program).
- You will need a DVD-R burner, some discs for calibration, and new blank single-layer DVD-Rs for your designs. Use the
  same disc model for calibration and for the final burns. A small, bright white light (a single-LED flashlight) is
  best for viewing the finished disc.

### 2. Calibrate the disc geometry in DIS and import the saved project

Geometry calibration maps each position in a picture to a data position on the disc. Do it in DiscImageStudio (DIS)
first.

- Follow the calibration tutorial of [DIS](https://github.com/JiaFeiMiao-K-Cat/DiscImageStudio): set up the initial
  geometry, then do the boundary and fine calibration.
- In DIS, apply the final calibration values to a DVD drawing project and press Ctrl+S. This saves a `.discproj` file,
  for example `MyDVDCalibration.discproj` (default folder: Documents → DiscImageStudio Projects).
- Start Disc Diffraction Studio. In the start window, click **Choose a DIS calibration file…** (1) and select that file.
- The window shows which DIS calibration these values come from (2). If DIS has a newer calibration with different
  values, the text turns red and names it; this usually means the new calibration was not applied to the project
  before it was saved. Apply it in DIS, save, and choose the file again.
- Tick the confirmation box (3) and click **Apply calibration and start designing** (4).

![The DIS calibration window](docs/guide/en/1-calibration.png)

The calibration is saved with your project, so next time just click **Open an existing project…** in this window. To
use a different calibration, choose **File → DIS calibration…** (Ctrl+Z undoes it). The Calibration section of the
Properties panel always shows which DIS calibration the project uses. With the wrong calibration the burned pictures
come out rotated and sheared; a single pack of blank discs can contain two kinds that need different calibrations.

### 3. Import media

- Click **Import media…** (1) and choose pictures, a video, an animated image (GIF), a `.glb` 3D model, or several
  pictures that make up the frames of one animation; or drag the files into the window. They appear on the
  **Media** shelf (2) with a thumbnail, the frame count and the size.
- Drag an item onto the disc where you want it, or double-click it (it goes to a free position at 12, 3, 6 or
  9 o'clock). The **Place on disc** window opens.

![Import media and the Media shelf](docs/guide/en/2-import.png)

### 4. Place it on the disc: position, effect and frames

![The Place on disc window](docs/guide/en/3-place.png)

| | Control | How to use it |
|---|---|---|
| 1 | Position | Where you dropped it, or 12, 3, 6 or 9 o'clock (24 × 24 mm at 43 mm from the center is the tested layout). |
| 2 | Effect | Stereo, B&W animation, Color animation (experimental), B&W flip (two frames), Color flip (experimental), Single picture, Floating figure and 3D model; see "Choosing media and effects" above for what each is good for. With a single photo, Stereo estimates the depth and creates the left- and right-eye pictures (Depth, Viewing distance and Views are set here). The line below describes how the picture will sit on the disc and how to view it; the program turns the viewing arrow to suit the effect. |
| 3 | Frames | The number of frames and the first and last frame of the source; frames are taken evenly in between. A B&W animation can have up to 255: more frames only make the motion smoother (brightness, depth and the viewing range stay the same); from 65 frames on, stripes become clearly visible. |
| 4 | Frame strip | The frames that will be used. |
| 5 | Choose frames… | Pick frames one by one (next step). |
| 6 | Picture orientation | As is, 90° clockwise, 180°, 90° counterclockwise: for a screen recording saved sideways. Remembered for each item. |
| 7 | Place on disc | Creates the object. Everything can be changed later in the Properties panel and undone with Ctrl+Z. |

Options not numbered in the screenshot:

| Option | What it does |
|---|---|
| Convergence | Shifts the frames so that the part you most want to see sharply stays in the same place in every frame; that part is the sharpest. **None**: the frames as they are. **Auto: top / middle / bottom fixed**: the program measures how the top (or middle, or bottom) of the picture moves between frames and shifts the frames back so that part stays put; it lies on the disc surface, things in front of it float out and things behind it sink in. **Auto: whole picture**: aligns the whole picture as well as possible. **Fixed shift per frame**: enter how many mm each frame moves relative to the previous one (positive is to the right); the mm value applies only to this option. For a video circling an object, Auto is usually the right choice. |
| Mask edges | Shifting the frames uncovers a strip along the edge; when ticked, that strip is masked. |
| Depth | Stereo from one photo only: the total front-to-back depth of the picture in mm. Larger values give more depth; too large and the edges of near objects smear. |
| Views | Stereo from one photo only: 2 gives a left/right pair; more views make a multi-view grayscale picture that you can look around as you turn the disc (the more views, the smoother). |
| Viewing distance | How far your eyes are from the disc when you view it; the picture is designed for this distance (default 50 cm; B&W animation 20 to 150 cm, stereo about 26 to 150 cm). At a different distance the two eyes are a different number of frames apart. |
| Figure (Floating figure) | **Paint the figure…** opens the picture enlarged, with the figure the program detected marked on it; correct it with the brushes. **Quick select** grows over similar colors and stops at strong edges (left button adds, right button removes); the **Edge brush** assigns each pixel under it to whichever side's colors it is closer to, for refining the outline; there are also brushes that add or erase directly. You can zoom and pan. **Depth** is how far behind the figure the background lies: larger values make the figure float more but blur the background more (8 mm is soft, 4 mm almost sharp). More **frames** make the background slide more smoothly. |
| Color (Floating figure) | Appears once the figure is chosen. Figure and background are grayscale by default. **Figure in color**: the colors are correct only when you look straight at it; turning changes them. **Background in color**: true color has only two pictures, one per eye, so the background only switches between two positions. |
| Carrier range | In the Properties panel, for B&W animation, Color animation and 3D models. **Standard** is the range of periods tested on real discs. **Wide** (experimental) spreads the frame periods further apart: less crosstalk between neighboring frames and a sharper picture, but less depth, and the frames at either end may be dark or show ghosting. |

The options for 3D models are described under [3D models](#3d-models).

### 5. Choose frames (optional)

**Choose frames…** opens the frame picker: the source plays at the top, the timeline (1) marks the chosen frames, and
every frame is shown below as a thumbnail (2).

![The frame picker](docs/guide/en/4-frames.png)

- **Play** (3) and pause, or step with the arrow keys; click thumbnails (or press Space) to select or deselect frames.
- **Spread evenly** (4) re-picks frames evenly between the first and last chosen frame; **Play selected frames only**
  (5) shows the result like a flip book.
- Click **Use these frames** (6). If you change the effect later, the picker opens again with your frames already
  selected.

### 6. Arrange the pictures on the disc

![Arranging on the disc](docs/guide/en/5-arrange.png)

- Click a picture (1) or its name in the object list (2). Drag to move it (it snaps to 12, 3, 6 and 9 o'clock; hold Alt
  to turn off snapping), drag a corner to resize it (Shift for a free aspect ratio), and double-click it to crop. A
  picture can cover almost the entire writable ring.
- The blue arrow shows the viewing direction: it points from the picture toward the viewer, and the bottom of the
  picture faces it. Drag it, or use the **Upright / Toward center / Away from center / Along the circle** buttons (3).
  The small round button next to the arrow rotates the picture 90° under the arrow.
- You can also change the effect here (in the Effect section further down): the frame picker opens first, and the arrow
  turns to suit the new effect.
- Objects may overlap: an object lower in the list covers those above it and shows them through its transparent areas.
- Keep the important parts inside the writable ring; a dashed outline means part of the picture lies outside it.

### 7. Check the hints and the diffraction preview, and adjust

![Hints](docs/guide/en/6-hints.png)

![Adjustments and the diffraction preview](docs/guide/en/6-properties.png)

| | Part | What it does |
|---|---|---|
| 1 | Hints | Up to five lines, most important first: red must be fixed, orange affects the result, gray is minor. A button at the end of a line applies the fix (for example **Auto brighten** or **Auto convergence**). Click a line for details. The media check looks at brightness, shake, uneven camera motion and how much neighboring frames differ. |
| 2 | Adjustments | Exposure, contrast, highlights, shadows, whites and blacks, temperature and tint, vibrance and saturation, a tone curve, per-color adjustments, and Brightness. The disc view updates immediately as you drag a slider; double-click a slider to reset it. **Auto brighten** raises dark media to the brightness the check asks for. |
| 3 | Diffraction preview | What the left and right eye see, computed from the viewing model (not a photo of a real disc). Drag **Turn** and **Tilt** to see what happens as you move the disc. Its brightness is absolute: dark media look dark here, just as on the disc. |

More options in the Properties panel:

| Option | Where | What it does |
|---|---|---|
| Stripe-free writing | Effect section of the object | No horizontal stripes, less ghosting between neighboring frames, and a finer picture (see "Holography"). For stereo, B&W animation, Floating figure and B&W flip with up to 64 frames, viewed by turning or tilting. Requires an NVIDIA graphics card: if one is present, it is on for newly placed objects; generating the ISO takes 30 seconds to 2 minutes longer per picture. Without one, the ordinary writing method is used. |
| Stagger along the track | Effect section of the object | Without stripe-free writing: breaks the stripes into very short segments so they are less visible. Off by default. |
| Reverse turning direction | Viewing section of the project | For pictures viewed by turning, reverses the order in which the frames change as you turn. On for new projects. |
| Design lamp distance | Viewing section of the project | How far the flashlight is from the center of the disc when you view it; every picture is designed for this distance (default 100 cm). Close (30 cm): much brighter, but blurs more easily and shows colored trails, so hold the lamp still; far (100 cm): sharp but dim; 60 cm is a compromise. Keep the lamp at this distance when viewing, or the stereo will not line up. |
| Steer the parity bytes | Writing section of the project | Fewer short slanted lines in the pictures and less haze in the background. Blue lines on the disc show where the correction is applied, outside the pictures; red dots are what cannot be removed (moving or shrinking the picture slightly reduces them). Requires an NVIDIA graphics card; generating the ISO takes about a minute longer. |
| Dark background | Writing section of the project | Makes the disc darker around the pictures. |

Save with Ctrl+S (a `.ddstudio.json` file alongside its `assets` folder). Ctrl+Z / Ctrl+Y undo and redo every change.

### 8. Burn the disc and view it

![The Burn disc window](docs/guide/en/7-burn.png)

- Insert a new blank single-layer DVD-R and click **Burn disc…** on the toolbar.
- Check the calibration (1), which shows which DIS calibration the values come from, and the ISO location (2) (next to
  the project by default; allow about 5 GB of free space).
- Tick **I confirm burning this disc now, once only, with no automatic retry if it fails** (3) and click **Burn disc** (4). If an ISO generated from the current project
  and calibration already exists, it is used; otherwise the ISO is generated first. The program then checks the drive
  and the disc, burns once at 4× (about 17 minutes) and reads back sample blocks to compare. A failed burn is never
  retried automatically, and the window cannot be closed while it burns. With an NVIDIA graphics card, ISO generation
  is accelerated on the card.
- **Generate ISO** (5) only creates the image; **Check drive** (6) only reads the drive, the disc and the image. To burn
  an existing ISO as is (another copy, or an image made from another project), click **Burn an existing ISO…** at the
  bottom left.
- If the image was made with a calibration other than the newest one in DIS, the window says so, and you must tick
  **This disc matches this calibration; burn with it** before burning.

To view the disc, rotate it in its own plane until a picture's arrow points at you. Pictures whose arrow points toward
or away from the center are viewed by turning the disc slowly left and right, with the lamp to the right of your line
of sight at about the height of the disc center; pictures whose arrow runs along the circle are viewed by tilting the
disc, with the lamp above your line of sight. Hold the lamp at the project's design lamp distance (about 1 m by
default). A small, bright lamp works best; a large or diffuse light blurs the pictures.

| File | What it is |
|---|---|
| `.discproj` | A DVD drawing project saved by DIS. Its geometry calibration is imported when you start a design. |
| `.ddstudio.json` | A project of this app, with its `assets` folder. |
| `.iso` | The DVD data image, ready to burn to a disc. The `_layout.json` next to it records which project and calibration it was made from. |

**Help → User guide** (or `UserGuide.html` in the package) explains every control.

## 3D models

A 3D model is rendered from many angles along an arc you choose; turning the disc left and right is like walking around
the model.

### Files

- glTF binary, `.glb` (a single file with its textures embedded). On the shelf, its thumbnail is rendered on the
  graphics card.
- From Blender: **File › Export › glTF 2.0**, format "glTF Binary (.glb)"; under **Include › Limit to**, tick "Visible
  Objects"; under **Data › Mesh**, tick "Apply Modifiers"; under **Data › Shape Keys**, untick; under **Animation › Rest
  & Ranges**, tick "Use Current Frame as Object Rest Transformations".
- MMD models: import them into Blender with MMD Tools, select all of the model's meshes, click **Convert to Blender** in
  **MMD panel › Model Setup › Material**, then export as above.

### Placing a model

The only effect available is 3D model. It is placed 24 mm high, with its width following the model's outline; scale and
crop it on the disc afterwards. Choose the **Writing** here:

- **Grating mosaic** (default): works like a B&W animation. Each view along the arc is rendered as a picture and placed
  on the disc with a grating period of its own; turning the disc shows one view after another. The two eyes see
  neighboring views, so the model is seen in depth too, with the same depth as the binary hologram, and it is slightly
  sharper than the binary hologram.
- **Binary hologram**: the hologram fringes are computed from the model itself; every point of the model sits at its
  own depth. Parts far from the disc surface have fainter lines; bolder lines help.

### Choose arc…

![The Choose arc window](docs/guide/en/8-model-arc.png)

Sets the axis the virtual camera rotates about and the angles it rotates from and to; turning the disc shows what the
camera sees along this arc.

| Option | What it does |
|---|---|
| Axis | Drag the cyan tip to change its direction; **Axis upright** makes it vertical. |
| Start, End | Drag the green and red handles on the ring, or type the angles. A larger rotation gives more depth, but parts far from the axis blur more; 40° or less is recommended, and beyond 60° the blur is obvious. |
| Pivot | Click the model to place the pivot at the middle of the model along that line of sight, or type its X, Y, Z (cm). The disc surface passes through the pivot: that layer does not move as the disc turns and is the sharpest, so put it on the face or the main subject. **Reset to model center** resets it. |
| Lay down | Lays the model along the track; you then tilt the disc to view it. |
| Parts | Only ticked parts are drawn (leave out rigid bodies, helper planes and the like). |
| Camera distance | Only zooms the small window at the bottom right, which shows the grayscale picture the camera sees at the slider position. |
| Animation frame | For an animated model: which frame's pose to use. |

### Choose style…

![The Choose style window](docs/guide/en/9-model-drawing.png)

Choose while watching the preview: the whole picture on the left, and a section enlarged to the disc's cell size on the
right (each small square is 0.025 mm).

| Option | What it does |
|---|---|
| Writing | Binary hologram or Grating mosaic (see above). |
| Style | **As lit**: the shading of the lights as rendered; **Outlines and flat tones**: black outlines with flat areas of tone, usually clearer on the disc. |
| Tones | The tones used for outlines and flat tones: **Three grays**, **Texture colors in two shades**, **White/gray/black (three tones)**. |
| Line width | Medium, bold or extra thick. Line width is measured on the disc: the larger the picture, the thinner the lines look. |

### Choose lighting…

| Option | What it does |
|---|---|
| Lighting | **Follow the camera** (three lights by default): the lights rotate with the camera for each view, so every view is lit the same way; **Fixed on the model**: light and shadow stay put on the model, like a real object under a fixed lamp. |
| Lights | Up to 4, positioned by dragging the colored dots, each with its own azimuth, elevation and brightness; plus ambient light. |
| Shadowed side | How bright the shadowed side is relative to the lit side (0 to 1); only for "Texture colors in two shades" and "White/gray/black (three tones)". |
| Cast shadows | Areas that are blocked receive no light from the lamp. |

In the Properties panel, a 3D model also has **Carrier range** (**Default**, or **Full**: a wider range of angles, but
the views at both ends may be faint or dark and show ghosting), **Viewing distance** and **Brightness**.

### Notes

- Rendering, previews and ISO generation for 3D models all run on the graphics card: **an NVIDIA graphics card with
  CUDA 13 installed is required** (see the next section). Without a usable card the program tells you what is missing,
  and 3D models cannot be placed.
- Parallax is horizontal only: turning shows other sides, tilting does not.
- The more detailed the model and the more views, the longer placing and generating take; changing the arc, style
  or lighting renders the views again.
- You are responsible for the copyright and license of the models you use.

## Graphics card (CUDA) and model downloads

### Graphics card

These features use an NVIDIA graphics card:

| Feature | Without the card |
|---|---|
| 3D models | Not available |
| Steer the parity bytes | Not available |
| Stripe-free writing | The ordinary writing method is used (with stripes); after generating, the program lists the pictures that did not get it |
| ISO generation | Runs on the CPU, more slowly |
| Cutting out a figure (Paint the figure) and estimating depth (stereo from one photo) | Runs on the CPU, about ten seconds longer per picture |

Requirements:

- An NVIDIA graphics card with compute capability 7.5 or higher (RTX 20 / GTX 16 series and newer).
- A driver that supports CUDA 13 (version 580 or later).
- [CUDA Toolkit 13](https://developer.nvidia.com/cuda-downloads), which you install yourself (CUDA is not included);
  running the cutout and depth models on the card also requires [cuDNN 9](https://developer.nvidia.com/cudnn).

When you turn on a feature that needs the card, the program checks these requirements and tells you what is missing.

### Model downloads

The models for cutting out figures and estimating depth are large and are not bundled with the program. The first time
a feature needs them, the program opens **Models to download**:

| Models | Used for | Size | Release file |
|---|---|---|---|
| SAM 2.1 large, InSPyReNet | Paint the figure (Floating figure) | about 1.26 GB | `DiscDiffractStudio-models-cutout-v1.0.0.zip` |
| Depth Anything V2 Small | Stereo from one photo | about 99 MB | `DiscDiffractStudio-models-depth-v1.0.0.zip` |

- **Download and install**: downloads from this project's Releases page, verifies every file and installs it; no
  restart is needed.
- **Choose a downloaded zip…**: without internet access, download the zip from the [v1.0.0 release](../../releases/tag/v1.0.0) on another
  computer, copy it over and choose it here.
- The models are installed in the program's `models` folder, or in `%LOCALAPPDATA%\DiscDiffractStudio\models` if that
  folder is not writable.

## What has been tested

- Other disc brands and burners have not been compared; a disc model you have not calibrated gives rotated and sheared
  pictures.

## Vibe coding

This project was created entirely by AI.

## Build from source

You need Windows x64, Python 3.13 and the .NET 10 SDK.

```bat
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python scripts\build_engine.py --check --no-models
powershell -ExecutionPolicy Bypass -File desktop\build.ps1 publish
```

The built program is `dist\DiscDiffractStudio\DiscDiffractStudio.exe`. The program downloads the models the first time
they are needed.

## License and attribution

The application code is licensed under the GNU General Public License v3.0 or later ([LICENSE](LICENSE)). It builds on
[DiscImageStudio](https://github.com/JiaFeiMiao-K-Cat/DiscImageStudio) for EFMPlus encoding, burning and calibration.
Upstream work, the third-party licenses included in the release and the licenses of the downloadable models are listed
in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

This program writes to discs and comes with no warranty (see the license): use blank discs, check the calibration, and
keep your own copies of anything important.
