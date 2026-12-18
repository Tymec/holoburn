# How it works

You don't need this page to make discs. It explains why they work, and why light and calibration matter so much.

## A disc is already a rainbow mirror

Data on a DVD sits in one long spiral. The turns are 0.74 micrometres apart, close to the size of light waves. A surface with such fine, regular lines is called a **diffraction grating**. It bends each colour of light in a slightly different direction. That is the rainbow you see on any disc.

## Data can steer light

A burner writes marks along the spiral, and the data decides how long the marks and gaps are. If the same pattern repeats, the marks form a second grating. Its spacing decides the direction in which the light leaves.

![A wide pattern sends the light back at a small angle, a fine pattern at a larger angle](../assets/wiki-grating.svg)

So by choosing the data, HoloBurn chooses where each spot on the disc shines. A spot can shine towards you, towards someone else, or almost nowhere, which looks black.

## From spots to a picture

HoloBurn divides the disc into cells of 0.05 mm, finer than you can see. Bright parts of the picture get more shining cells, and dark parts get more black ones. This is how newspapers print photos with only black ink.

For this it must know exactly where on the disc each byte lands. The spiral goes around tens of thousands of times, so a tiny error in its spacing adds up and bends the picture into a swirl. That is why each batch of discs needs a [calibration](Calibration.md).

## From a picture to 3D

You see depth because your two eyes look from slightly different places. A hologram disc does the same. It shows one picture to your left eye and another to your right eye.

![Neighbouring cells hold different views and send them in different directions, so each eye receives its own view](../assets/wiki-views.svg)

HoloBurn draws the object from several angles. Those are the **views**. Neighbouring cells belong to different views, and each view uses its own pattern, so it leaves the disc in its own direction. When you move your head, your eyes move into the next views and the object seems to turn.

This also explains some limits:

- **More views are dimmer**, because each one gets a smaller share of the cells.
- **The effect is sideways only**, because the patterns run along the track and can only steer light in that direction. A [vertical](Vertical-Parallax.md) disc uses the same thing after a quarter turn.
- **You need one small light.** A large lamp sends light in from many directions. Each makes its own picture in another place, and together they blur.
- **There is no real colour.** The colour you see depends on the angle, not on the picture.

A [tilt disc](Tilt.md) uses the same trick with larger angles. There, both eyes see the same picture, and tipping the disc changes it.

## Is it a real hologram?

Not in the strict sense. A classic hologram records light waves with a laser in a lab. These discs show several flat pictures in different directions. The correct name is a diffractive stereogram. People call it a hologram because it looks like one: a solid object in a flat disc, without glasses.

## Who worked this out

HoloBurn puts an interface around other people's work: HoloStudio3D, DiscImageStudio and disc-probe. The 2D pictures on CD are drawn by DiscImageStudio's CD engine. The [README](../../README.md) has the credits and links.
