// HoloBurn change to HoloStudio3D (https://github.com/drewmedina55-ux/HoloStudio3D, GPL-3.0-or-later).
// This file is licensed GPL-3.0-or-later, not MIT. See NOTICE.md. Modified: 2026-12-13.
using DiscImageStudio.Core;
using DvdImageSolver.Solver;

namespace Disc3DLab;

/// <summary>
/// HoloBurn addition: a DVD-R test disc that shows whether neighbouring turns of the spiral keep a
/// fixed position relative to each other (docs/specs/vertical-parallax.md, option 3).
///
/// Every test ring is one slanted grating. Along the track it alternates between two byte textures
/// (a "chop"), and each turn repeats the turn before it moved on by a quarter of a repeat. Across the
/// radius that gives a period of four tracks, which throws its own colours toward and away from the
/// viewer, but only if the burner really puts each turn where the spiral model says. The chop length
/// sets how exact that has to be, so the rings sweep it from 50 um down to 2.3 um. A byte choice can't
/// control less than one 16-bit code word (2.13 um). A chop of exactly one word would also beat with the
/// word grid, so the shortest one stays a little above it.
/// </summary>
internal sealed class TrackAlignmentLayout : IDiffractionLayout
{
    /// <summary>How far each turn is moved on, in repeats. 1/4 leaves the same room for error both ways.</summary>
    public const double PhasePerTurn = .25;

    public enum RingKind { Turns, Chop, Along, Plain }

    public sealed record Ring(RingKind Kind, double ChopUm = 0);

    /// <summary>
    /// Inside to outside. Long and short chops are mixed on purpose: an error that grows toward the rim
    /// then can't be mistaken for one that depends on the chop length.
    /// </summary>
    public static readonly Ring[] Rings =
    [
        new(RingKind.Turns),
        new(RingKind.Chop, 15), new(RingKind.Chop, 3.2), new(RingKind.Chop, 50),
        new(RingKind.Chop, 7), new(RingKind.Chop, 2.3), new(RingKind.Chop, 34),
        new(RingKind.Chop, 10), new(RingKind.Chop, 4.7), new(RingKind.Chop, 23),
        new(RingKind.Along),
        new(RingKind.Plain),
    ];

    // Same ring positions as the 12-ring test disc, so DiscWriter.Verify checks the middle of every ring.
    private const double FirstRadius = TestDiscLayout.FirstRadius, RingPitch = TestDiscLayout.RingPitch, Gap = TestDiscLayout.Gap;

    // The byte textures Disc Image Studio uses for dark and light.
    private const byte Dark = 0xA5, Light = 0x92;

    // Indices into Gratings, after the 12 rings. Scrambled + ring is a ring's comparison segment.
    private const int Random = 12, Ink = 13, Paper = 14, Scrambled = 15;
    private readonly LabelMask _labels = new();

    public TrackAlignmentLayout()
    {
        Grating[] rings = new Grating[Rings.Length];
        for (int i = 0; i < Rings.Length; i++)
            rings[i] = Rings[i].Kind switch
            {
                RingKind.Along => Grating.Constant(Light, 16),
                RingKind.Plain => Grating.Random,
                // Named only for the map and the verify log: the real byte comes from ByteAt(sample).
                _ => new Grating($"ring{i + 1}", Name(Rings[i]), double.NaN, _ => Dark),
            };
        // Comparison segments carry the random mix's code so the map draws them grey like the background.
        Gratings = [.. rings, Grating.Random, Grating.Constant(Dark, 6.4), Grating.Constant(Light, 16),
            .. rings.Select(_ => Grating.Random)];

        for (int k = 0; k < 4; k++)
        {
            // Ring numbers in the comparison segments (L and R letters on the plain ring).
            for (int ring = 0; ring < Rings.Length; ring++)
                _labels.Draw((ring + 1).ToString(System.Globalization.CultureInfo.InvariantCulture),
                    (2 * k + 1) * Math.PI / 4, MidRadius(ring), .16);
            _labels.Draw(k % 2 == 0 ? "L" : "R", k * Math.PI / 2, MidRadius(Rings.Length - 1), .2);
        }
    }

    public IReadOnlyList<Grating> Gratings { get; }

    public static double MidRadius(int ring) => FirstRadius + ring * RingPitch + (RingPitch - Gap) / 2;

    /// <summary>Whole repeats (one dark plus one light stretch) in a turn; 0 for the turns-only ring.</summary>
    public static long RepeatsPerTurn(int ring) => Rings[ring].Kind == RingKind.Chop
        ? (long)Math.Round(2 * Math.PI * MidRadius(ring) * 1000 / (2 * Rings[ring].ChopUm)) : 0;

    public int GratingAt(double x, double y)
    {
        int label = _labels.At(x, y);
        if (label == 1) return Ink;
        if (label == 2) return Paper;
        double offset = Math.Sqrt(x * x + y * y) - FirstRadius;
        if (offset < 0) return Random;
        int ring = (int)(offset / RingPitch);
        if (ring >= Rings.Length || offset - ring * RingPitch >= RingPitch - Gap) return Random;
        return (Segment(x, y) & 1) == 0 ? ring : Scrambled + ring;
    }

    /// <summary>Eight 45 degree segments centred on 12 o'clock, clockwise: L, scrambled, R, scrambled, L, ...</summary>
    private static int Segment(double x, double y)
    {
        double angle = Math.Atan2(x, -y) + Math.PI / 8;
        if (angle < 0) angle += 2 * Math.PI;
        return (int)(angle / (Math.PI / 4)) & 7;
    }

    public byte ByteAt(DvdCodewordSample sample)
    {
        int index = GratingAt(sample.Xmm, sample.Ymm);
        int ring = index >= Scrambled ? index - Scrambled : index;
        // Labels and the gaps between rings; the along-track and plain rings have no turn pattern to scramble.
        if (ring >= Rings.Length || Rings[ring].Kind is RingKind.Along or RingKind.Plain)
            return Gratings[index].ByteAt(sample.GlobalCodewordIndex);

        double turns = sample.TrackAngleRadians / (2 * Math.PI);
        double turn = Math.Floor(turns);
        double repeats = RepeatsPerTurn(ring) * (turns - turn); // whole repeats per turn: no jump where the turn ends
        repeats += Segment(sample.Xmm, sample.Ymm) switch
        {
            0 or 4 => PhasePerTurn * turns,
            2 or 6 => -PhasePerTurn * turns,
            _ => Scramble((ulong)turn), // what a ring looks like when the turns don't line up
        };
        return repeats - Math.Floor(repeats) < .5 ? Light : Dark;
    }

    /// <summary>A stable pseudo-random number in [0, 1) for a turn.</summary>
    private static double Scramble(ulong turn)
    {
        ulong h = unchecked((turn + 1) * 0x9E3779B97F4A7C15UL);
        h = unchecked((h ^ (h >> 30)) * 0xBF58476D1CE4E5B9UL);
        h = unchecked((h ^ (h >> 27)) * 0x94D049BB133111EBUL);
        return ((h ^ (h >> 31)) >> 11) * (1.0 / (1UL << 53));
    }

    private static string Name(Ring ring) => ring.Kind switch
    {
        RingKind.Turns => "no chop, turns only (control)",
        RingKind.Chop => $"chop {ring.ChopUm:0.0} um, repeat {2 * ring.ChopUm:0.0} um",
        RingKind.Along => "along-track grating 92 (control)",
        _ => "plain random mix (control)",
    };

    public string Describe(DvdGeometry g)
    {
        DvdTrackGeometry track = DvdTrackGeometry.Create(g.InnerMm, g.OuterMm, g.Sectors * 38688d * g.BitNm * 1e-6,
            g.PitchLinear, g.PitchQuadratic, g.PitchCubic);
        var lines = new List<string>
        {
            "TRACK ALIGNMENT TEST - KEY",
            $"Disc layout preset: {g.Name} ({g.Id}), {g.SectorText}, channel bit {g.BitNm} nm",
            "",
            "Question: does each turn of the spiral keep a fixed position next to the turn before it?",
            "Rings are numbered 1 (innermost) to 12 (outermost); the numbers are printed between the test segments.",
            "Around each ring: L segments at 12 and 6 o'clock, R segments at 3 and 9 o'clock (letters on ring 12),",
            "and comparison segments in between, where the turns are scrambled on purpose.",
            "",
            "Ring  Pattern                             Radius (mm)   Disc tilt (blue 450 / green 550 / red 650 nm)  Off 12 o'clock",
        };
        for (int i = 0; i < Rings.Length; i++)
        {
            double r = MidRadius(i), pitchUm = track.RadialGrowthAtRadius(r) * 2 * Math.PI * 1000;
            string look = "-";
            if (Rings[i].Kind is RingKind.Turns or RingKind.Chop)
            {
                double along = RepeatsPerTurn(i) / (2 * Math.PI * r * 1000), across = PhasePerTurn / pitchUm;
                double frequency = Math.Sqrt(along * along + across * across);
                string tilt = string.Join(" / ", new[] { .45, .55, .65 }.Select(w => $"{Math.Asin(w * frequency / 2) * 180 / Math.PI:0.0}"));
                look = $"{tilt + " deg",-46} {Math.Atan2(along, across) * 180 / Math.PI:0} deg";
            }
            else if (Rings[i].Kind == RingKind.Along) look = "lights when tilted left/right, not toward/away";
            lines.Add($"{i + 1,4}  {Name(Rings[i]),-34}  {r - (RingPitch - Gap) / 2:0.0}-{r + (RingPitch - Gap) / 2:0.0}     {look}");
        }
        string order = string.Join(", ", Enumerable.Range(0, Rings.Length).Where(i => Rings[i].Kind == RingKind.Chop)
            .OrderByDescending(i => Rings[i].ChopUm).Select(i => $"{i + 1} ({Rings[i].ChopUm:0.0})"));
        lines.AddRange(
        [
            "",
            $"Rings from the longest chop to the shortest (um): {order}",
            "The order on the disc is mixed, so a problem that grows toward the rim doesn't look like a chop limit.",
            "",
            "HOW TO LOOK",
            "1. Dark room, one small bright light (phone flashlight or bare LED) close to your head, in line with",
            "   you and the disc. 'Disc tilt' above is for that setup, counted from where you see the mirror image.",
            "2. Turn an L segment to 12 o'clock. Tilt the top of the disc slowly away from you, then toward you.",
            "   A ring that lines up shows one clear colour that runs through the rainbow as you tilt.",
            "   Short chops light up to the side of 12 o'clock ('Off 12 o'clock'): left for L, right for R.",
            "   Turn the disc a little until the ring lights.",
            "3. Compare with the scrambled segments beside it, then do the same with an R segment.",
            "4. Ignore the big rainbow at steeper tilts: that's the normal DVD track pitch.",
            "",
            "WHAT IT MEANS",
            "* Check ring 1 first. It needs no alignment. If it shows no colour band, the marks are too faint or the",
            "  angle is wrong, and the disc says nothing about the other rings.",
            "* Ring 11 should flash when you tilt left/right, and ring 12 should show no colour band of its own.",
            "* Clear colour, same tilt for L and R: the turns line up at that chop length.",
            "* Clear colour, but L and R need a different tilt, or the colour changes across the ring: the turns hold",
            "  together but each one slips by a steady amount. The disc layout preset is slightly off for this blank.",
            "  Slip per turn = chop / 2 x (R tilt - L tilt) / (R tilt + L tilt), using the same colour for both and a",
            "  chop of 7 um or more. Positive: each turn lands further clockwise than planned. This only works while",
            "  the slip is under half the chop length, so start from the longest chop.",
            "* No clear colour, same as the scrambled segments: the turns don't line up at that chop length.",
            "  Expect that once the turns wander by about a quarter of the chop length.",
            "  The shortest chops are fainter even on a perfect disc (2.3 um: about half as bright as the long ones).",
            "Write down the shortest chop that still shows a clear colour, and take a photo.",
        ]);
        return string.Join(Environment.NewLine, lines);
    }
}
