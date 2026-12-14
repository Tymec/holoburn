// HoloBurn change to HoloStudio3D (https://github.com/drewmedina55-ux/HoloStudio3D, GPL-3.0-or-later).
// This file is licensed GPL-3.0-or-later, not MIT. See NOTICE.md. Modified: 2026-12-14.
using DiscImageStudio.Core;
using DvdImageSolver.Solver;

namespace Disc3DLab;

/// <summary>
/// HoloBurn addition: a DVD-R test disc that shows whether a burned disc can change with both left/right
/// and up/down head movement (docs/specs/vertical-parallax.md, full parallax).
///
/// One small lamp sits on the disc's axis. For a lamp L and an eye E, the grating that sends the lamp's
/// light from a point P of the disc into the eye has the phase (|P-L| + |P-E|) / wavelength: a zone plate.
/// Its gradient is mostly across the tracks (the deflection toward the hub) with a small part along them
/// (left/right), so it needs far less turn-to-turn alignment than the usual side-lamp grating. Every code
/// word gets the light or the dark byte from that phase at its own place on the spiral, so the grating
/// changes across a patch and the whole patch lights for one head position.
///
/// The disc has two sides. Side 1 (at 6 o'clock) has nine digits, one for each of 3 x 3 head positions.
/// Side 2 (turn the disc half a turn) has a cross floating in front of the disc and a frame behind it,
/// drawn for the same nine head positions. A ring near the rim is aimed at the middle position: it is a
/// plain radial grating that needs no alignment at all, so it shows whether the lamp is right.
/// </summary>
internal sealed class DirectionTestLayout : IDiffractionLayout
{
    public const double LampMm = 300, EyeMm = 500, WavelengthMm = 550e-6;

    /// <summary>
    /// Head positions from the hole, in mm: left to right, then from right above it toward you. None is on the
    /// far side, so a phone torch whose body points away from you hides nothing.
    /// </summary>
    public static readonly double[] EyeX = [-28, 0, 28];
    public static readonly double[] EyeY = [0, 35, 70];

    // Digit patches on side 1, in disc mm (y down, toward the viewer): same arrangement as the head positions.
    public static readonly double[] PatchX = [-8, 0, 8];
    public static readonly double[] PatchY = [31, 39, 47];
    public const double DigitDotMm = .9;

    // Side 2 object, in the viewer's frame after the half turn.
    public const double ObjectY = 41, FrameHalf = 7, CrossHalf = 3.5, Stroke = 1.4, NearMm = 15, FarMm = -15;

    public const double RingInner = 53.5, RingOuter = 56.5, BlockMm = .2;

    // The byte textures Disc Image Studio uses for dark and light.
    private const byte Dark = 0xA5, Light = 0x92;

    private const int Views = 9, Carrier = 9, Background = 10, Ink = 12, Paper = 13;

    public DirectionTestLayout()
    {
        Grating Aimed(string code, string name) => new(code, name, double.NaN, _ => Dark);
        Gratings =
        [
            .. Enumerable.Range(1, Views).Select(k => Aimed($"V{k}", $"aimed at head position {k}")),
            Aimed("C", "radial grating aimed at the middle position"),
            Grating.Random, Grating.Random, Grating.Constant(Dark, 6.4), Grating.Constant(Light, 16),
        ];
    }

    public IReadOnlyList<Grating> Gratings { get; }

    public int GratingAt(double x, double y)
    {
        double r = Math.Sqrt(x * x + y * y);
        if (r >= RingInner && r < RingOuter) return Carrier;
        // Side numbers, each upright for a viewer who has that side at the bottom.
        for (int side = 1; side <= 2; side++)
        {
            double sign = side == 1 ? 1 : -1, u = sign * x, v = sign * y - 25.6;
            if (Math.Abs(u) < 1.4 && Math.Abs(v) < 1.2) return InDigit(side, u, v, .25) ? Ink : Paper;
        }
        for (int row = 0; row < 3; row++)
        for (int col = 0; col < 3; col++)
            if (InDigit(row * 3 + col + 1, x - PatchX[col], y - PatchY[row], DigitDotMm))
                return row * 3 + col;
        if (y < 0) return ObjectView(-x, -y, x, y);
        return Background;
    }

    /// <summary>Whether a point, measured from the digit's middle (v down), is on the 5 x 7 dot digit.</summary>
    private static bool InDigit(int digit, double u, double v, double dot)
    {
        int gx = (int)Math.Floor(u / dot + 2.5), gy = (int)Math.Floor(v / dot + 3.5);
        return gx is >= 0 and < 5 && gy is >= 0 and < 7 && LabelMask.Font[(char)('0' + digit)][gy * 6 + gx] == '1';
    }

    /// <summary>
    /// The head position that gets this block of the side 2 object: each of the nine draws the cross and
    /// frame as they look from there, and a block lit by several is shared out among them.
    /// </summary>
    private static int ObjectView(double vx, double vy, double x, double y)
    {
        if (Math.Abs(vx) > FrameHalf + 4 || Math.Abs(vy - ObjectY) > FrameHalf + 4) return Background;
        Span<int> seen = stackalloc int[Views];
        int count = 0;
        for (int view = 0; view < Views; view++)
            if (OnCross(vx, vy, view) || OnFrame(vx, vy, view)) seen[count++] = view;
        if (count == 0) return Background;
        long block = (long)Math.Floor(x / BlockMm) + 3 * (long)Math.Floor(y / BlockMm);
        return seen[(int)(((block % count) + count) % count)];
    }

    private static bool OnCross(double vx, double vy, int view)
    {
        (double u, double v) = Seen(vx, vy, view, NearMm);
        return (Math.Abs(u) < Stroke / 2 && Math.Abs(v) < CrossHalf) || (Math.Abs(v) < Stroke / 2 && Math.Abs(u) < CrossHalf);
    }

    private static bool OnFrame(double vx, double vy, int view)
    {
        (double u, double v) = Seen(vx, vy, view, FarMm);
        double edge = Math.Max(Math.Abs(u), Math.Abs(v));
        return edge < FrameHalf && edge >= FrameHalf - Stroke;
    }

    /// <summary>
    /// Where the line from a head position through a disc point meets the plane at depth <paramref name="h"/>,
    /// measured from the object's middle there. The middle head position (5) sees cross and frame concentric.
    /// </summary>
    public static (double U, double V) Seen(double vx, double vy, int view, double h)
    {
        double ex = EyeX[view % 3], ey = EyeY[view / 3], scale = (EyeMm - h) / EyeMm;
        return (ex + (vx - ex) * scale, ey + (vy - ey) * scale - (EyeY[1] + (ObjectY - EyeY[1]) * scale));
    }

    /// <summary>Grating phase, in cycles, at a disc point for the eye at (ex, ey) and the lamp on the axis.</summary>
    public static double Cycles(double x, double y, double ex, double ey) =>
        (Math.Sqrt(x * x + y * y + LampMm * LampMm)
            + Math.Sqrt((x - ex) * (x - ex) + (y - ey) * (y - ey) + EyeMm * EyeMm)) / WavelengthMm;

    public byte ByteAt(DvdCodewordSample sample)
    {
        double x = sample.Xmm, y = sample.Ymm;
        int index = GratingAt(x, y);
        double ex = 0, ey = 0;
        if (index < Views)
        {
            // Side 2 is drawn for a viewer who has turned the disc half a turn, so the head positions turn too.
            double sign = y < 0 ? -1 : 1;
            ex = sign * EyeX[index % 3];
            ey = sign * EyeY[index / 3];
        }
        else if (index != Carrier) return Gratings[index].ByteAt(sample.GlobalCodewordIndex);
        double cycles = Cycles(x, y, ex, ey);
        return cycles - Math.Floor(cycles) < .5 ? Light : Dark;
    }

    public string Describe(DvdGeometry g) => string.Join(Environment.NewLine,
    [
        "DIRECTION TEST - KEY",
        $"Disc layout preset: {g.Name} ({g.Id}), {g.SectorText}, channel bit {g.BitNm} nm",
        "",
        "Question: can this disc change with both left/right and up/down head movement?",
        "",
        "SET UP",
        "1. Dark room. Disc flat on a table, label side down, with the small 1 toward you.",
        $"2. Hold the phone torch {LampMm / 10:0} cm straight above the hole, facing down. Keep the light at the edge of the",
        "   phone nearest you, with the rest of the phone pointing away, so it hides nothing.",
        $"3. Look with one eye from about {EyeMm / 10:0} cm above the disc.",
        "",
        "THE LAMP CHECK",
        "Look from right above the hole (position 2). A thin ring near the rim glows in one colour. Nothing there:",
        "check that the lamp is straight above the hole. Without this ring the rest says nothing.",
        "",
        "SIDE 1: NINE DIGITS",
        "Below the hole there is room for nine digits, placed like the keys 1 to 9. Each one lights only from",
        "one head position, the matching one:",
        $"   left / middle / right = head {EyeX[2] / 10:0.0} cm left, in the middle, {EyeX[2] / 10:0.0} cm right",
        "   top row (1 2 3) = head right above the hole",
        $"   middle row (4 5 6) = head {EyeY[1] / 10:0.0} cm toward you",
        $"   bottom row (7 8 9) = head {EyeY[2] / 10:0.0} cm toward you",
        "Move your head slowly. A digit is lit for only a small left/right range, so sweep left and right at",
        "each of the three distances. Write down which digits you saw.",
        "",
        "SIDE 2: TWO DEPTHS",
        "Turn the disc half a turn (small 2 toward you) and keep the lamp where it is. A cross floats in front",
        "of a square frame. From position 5 the cross sits in the centre of the frame; from the other positions",
        "it moves off centre, the opposite way to your head. It is dimmer than the digits.",
        "",
        "WHAT IT MEANS",
        "* Different digits for left/right AND for the three distances toward you: full parallax works on this disc.",
        "* Only one column or only one row changes: parallax on one axis only.",
        "* Colour changes with head position, or a digit shows faintly again in another colour: that is normal.",
        "* Ring lit, no digits: the turns don't hold together well enough. Take a photo.",
    ]);
}
