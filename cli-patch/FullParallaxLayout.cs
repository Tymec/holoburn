// HoloBurn change to HoloStudio3D (https://github.com/drewmedina55-ux/HoloStudio3D, GPL-3.0-or-later).
// This file is licensed GPL-3.0-or-later, not MIT. See NOTICE.md. Modified: 2026-12-23.
using System.Buffers.Binary;
using DvdImageSolver.Solver;

namespace Disc3DLab;

/// <summary>
/// HoloBurn addition: the disc layout of a full parallax picture (docs/specs/full-parallax.md, experimental).
///
/// It reads a phase atlas file (HBFP1) once. The file is planned in Python: a list of patches (ring sectors, each
/// one zone plate aimed at one eye position) and blocks of small cells, each with a table of phases. Every code
/// word gets the light or the dark byte from its own place on the spiral. The rules are in the spec, "Which byte a
/// code word gets", and must give the same bytes as Atlas.contrast in app/full_parallax.py. Check mode
/// (full-parallax --check) compares the two.
///
/// All phases are doubles: they are near a million cycles. Nothing changes after loading, so any number of
/// threads can ask for bytes at once.
/// </summary>
internal sealed class FullParallaxLayout : IDiffractionLayout
{
    private const int HeaderBytes = 40, PatchBytes = 56, BlockBytes = 160, Version = 1;
    private const int PointHeaderBytes = 9, PointBytes = 25;
    private const uint RandomPerTurn = 1;

    /// <summary>Slack in mm on a block's radius range, which only lets the layout skip blocks early.</summary>
    private const double RadiusSlackMm = 1e-6;

    private readonly record struct Patch(
        double RIn, double ROut, double ClockDeg, double HalfDeg, double Ex, double Ey, uint Flags);

    /// <param name="Eyes">x, y of the middle, left, right, near and far eye places.</param>
    /// <param name="Table">Per cell, row by row: the number of its phase table, or -1 for a dark cell.</param>
    /// <param name="Codes">The phase tables one after the other, one byte per value.</param>
    private sealed record Block(
        double X0, double Y0, double Cell, long Nx, long Ny, double[] Eyes,
        double Ac, double Bc, double Su, double Sv, int[] Table, byte[] Codes, double RMin, double RMax);

    private readonly Patch[] _patches;
    private readonly Block[] _blocks;
    private readonly int _n;
    private readonly double _levels, _wavelengthUm, _lampMm, _eyeMm, _lampSquared, _eyeSquared, _waveMm;
    private readonly byte _light, _dark;
    private readonly string _medium;

    public static FullParallaxLayout Load(string path) => new(File.ReadAllBytes(path));

    private FullParallaxLayout(byte[] data)
    {
        Cursor file = new(data);
        ReadOnlySpan<byte> head = file.Take(HeaderBytes);
        if (!head[..5].SequenceEqual("HBFP1"u8) || head[5] != Version)
            throw new InvalidDataException($"Not an HBFP1 version {Version} atlas.");
        int medium = head[6], bits = head[7];
        _light = head[8];
        _dark = head[9];
        _n = BinaryPrimitives.ReadUInt16LittleEndian(head[10..]);
        int blocks = BinaryPrimitives.ReadUInt16LittleEndian(head[12..]);
        int patches = BinaryPrimitives.ReadUInt16LittleEndian(head[14..]);
        _wavelengthUm = F64(head, 16);
        _lampMm = F64(head, 24);
        _eyeMm = F64(head, 32);
        bool dvd = medium == 1 && _light == 0x92 && _dark == 0xA5;
        bool bd = medium == 2 && _light == 0x9E && _dark == 0x22;
        if (!(dvd || bd) || (bits != 4 && bits != 8) || _n < 2 || _n % 2 != 0)
            throw new InvalidDataException("The atlas header has an unknown medium, byte pair, phase size or table size.");
        _medium = dvd ? "DVD" : "BD";
        _levels = 1 << bits;
        _lampSquared = _lampMm * _lampMm;
        _eyeSquared = _eyeMm * _eyeMm;
        _waveMm = _wavelengthUm * 1e-3;

        _patches = new Patch[patches];
        for (int k = 0; k < patches; k++)
        {
            ReadOnlySpan<byte> p = file.Take(PatchBytes);
            _patches[k] = new Patch(F64(p, 0), F64(p, 8), F64(p, 16), F64(p, 24), F64(p, 32), F64(p, 40), U32(p, 48));
        }

        _blocks = new Block[blocks];
        for (int k = 0; k < blocks; k++) _blocks[k] = ReadBlock(file, bits);
        if (!file.AtEnd) throw new InvalidDataException("The atlas file has bytes left over.");

        Gratings = [Grating.Constant(_light, 16), Grating.Constant(_dark, 16)];
    }

    private Block ReadBlock(Cursor file, int bits)
    {
        ReadOnlySpan<byte> head = file.Take(BlockBytes);
        double x0 = F64(head, 0), y0 = F64(head, 8), cell = F64(head, 16);
        long nx = U32(head, 24), ny = U32(head, 28);
        double[] eyes = new double[10];
        for (int k = 0; k < eyes.Length; k++) eyes[k] = F64(head, 40 + 8 * k);
        double ac = F64(head, 120), bc = F64(head, 128), su = F64(head, 136), sv = F64(head, 144);
        long count = U32(head, 152);

        ulong cells = (ulong)nx * (ulong)ny;
        ReadOnlySpan<byte> lit = file.Take(cells > long.MaxValue ? long.MaxValue : (long)cells);
        int[] table = new int[lit.Length];
        int found = 0;
        for (int k = 0; k < lit.Length; k++) table[k] = lit[k] != 0 ? found++ : -1;
        if (found != count) throw new InvalidDataException("Atlas block: the lit count does not match its flags.");

        long values = (long)_n * _n, stored = values * bits / 8;
        // Dividing first keeps a nonsense header from overflowing: too many tables is a short file anyway.
        ReadOnlySpan<byte> raw = file.Take(count > int.MaxValue / stored ? long.MaxValue : count * stored);
        if (count * values > Array.MaxLength) throw new InvalidDataException("The atlas has too many cells for one block.");
        byte[] codes = new byte[count * values];
        if (bits == 8)
            raw.CopyTo(codes);
        else
            for (int k = 0; k < raw.Length; k++) // even values in the low half
            {
                codes[2 * k] = (byte)(raw[k] & 15);
                codes[2 * k + 1] = (byte)(raw[k] >> 4);
            }

        // The radii the block can reach, from its rectangle: a word outside them needs no cell lookup.
        double x1 = x0 + nx * cell, y1 = y0 + ny * cell;
        double left = Math.Min(x0, x1), right = Math.Max(x0, x1), top = Math.Min(y0, y1), bottom = Math.Max(y0, y1);
        double farX = Math.Max(Math.Abs(left), Math.Abs(right)), farY = Math.Max(Math.Abs(top), Math.Abs(bottom));
        double nearX = Math.Max(0, Math.Max(left, -right)), nearY = Math.Max(0, Math.Max(top, -bottom));
        return new Block(x0, y0, cell, nx, ny, eyes, ac, bc, su, sv, table, codes,
            Math.Sqrt(nearX * nearX + nearY * nearY) - RadiusSlackMm,
            Math.Sqrt(farX * farX + farY * farY) + RadiusSlackMm);
    }

    /// <summary>Whether this layout can be written with a DVD preset.</summary>
    public bool IsDvd => _medium == "DVD";

    public string Medium => _medium;

    /// <summary>The light byte first, then the dark byte.</summary>
    public IReadOnlyList<Grating> Gratings { get; }

    /// <summary>For the map and the verify log, which have no spiral angle: patches with a random phase per turn show turn 0.</summary>
    public int GratingAt(double x, double y) => IsLight(x, y, 0) ? 0 : 1;

    public byte ByteAt(DvdCodewordSample sample) =>
        IsLight(sample.Xmm, sample.Ymm, sample.TrackAngleRadians) ? _light : _dark;

    /// <summary>The rules of the spec, in order: patches, then blocks, and dark for the rest.</summary>
    private bool IsLight(double x, double y, double theta)
    {
        double r = Math.Sqrt(x * x + y * y);
        foreach (Patch p in _patches)
        {
            if (!(r >= p.RIn && r < p.ROut)) continue;
            double off = (Math.Atan2(x, y) * (180.0 / Math.PI) - p.ClockDeg + 180.0) % 360.0;
            if (off < 0) off += 360.0;
            off -= 180.0;
            if (!(off >= -p.HalfDeg && off < p.HalfDeg)) continue;
            double q = (p.Flags & RandomPerTurn) != 0
                ? Scramble(unchecked((ulong)(long)Math.Floor(theta / Math.Tau))) : 0;
            return Bright(q - Cycles(ToLamp(x, y), x, y, p.Ex, p.Ey));
        }

        foreach (Block b in _blocks)
        {
            if (r < b.RMin || r > b.RMax) continue;
            double i = Math.Floor((x - b.X0) / b.Cell), j = Math.Floor((y - b.Y0) / b.Cell);
            if (!(i >= 0 && i < b.Nx && j >= 0 && j < b.Ny)) continue;
            int rank = b.Table[(long)j * b.Nx + (long)i];
            if (rank < 0) continue;

            double toLamp = ToLamp(x, y);
            double[] e = b.Eyes;
            double middle = Cycles(toLamp, x, y, e[0], e[1]);
            double p1 = (Cycles(toLamp, x, y, e[4], e[5]) - Cycles(toLamp, x, y, e[2], e[3])) / b.Su;
            double p2 = (Cycles(toLamp, x, y, e[8], e[9]) - Cycles(toLamp, x, y, e[6], e[7])) / b.Sv;
            double c00 = middle - b.Ac * p1 - b.Bc * p2;
            // Fraction can round up to 1, so both indices wrap.
            int j1 = (int)Math.Floor(Fraction(-p1) * _n) % _n, j2 = (int)Math.Floor(Fraction(-p2) * _n) % _n;
            return Bright(b.Codes[((long)rank * _n + j2) * _n + j1] / _levels - c00);
        }
        return false;
    }

    private double ToLamp(double x, double y) => Math.Sqrt(x * x + y * y + _lampSquared);

    /// <summary>Zone plate phase in cycles for the eye at (ex, ey); toLamp is <see cref="ToLamp"/> of the same point.</summary>
    private double Cycles(double toLamp, double x, double y, double ex, double ey) =>
        (toLamp + Math.Sqrt((x - ex) * (x - ex) + (y - ey) * (y - ey) + _eyeSquared)) / _waveMm;

    private static bool Bright(double phase) => Math.Cos(Math.Tau * phase) >= 0;

    private static double Fraction(double v)
    {
        double f = v % 1.0;
        return f < 0 ? f + 1.0 : f;
    }

    /// <summary>A stable pseudo-random number in [0, 1) for a turn, as in TrackAlignmentLayout.cs.</summary>
    private static double Scramble(ulong turn)
    {
        ulong h = unchecked((turn + 1) * 0x9E3779B97F4A7C15UL);
        h = unchecked((h ^ (h >> 30)) * 0xBF58476D1CE4E5B9UL);
        h = unchecked((h ^ (h >> 27)) * 0x94D049BB133111EBUL);
        return ((h ^ (h >> 31)) >> 11) * (1.0 / (1UL << 53));
    }

    /// <summary>
    /// Compares ByteAt with a points file written by tests/full_parallax_points.py: "HBFPP", a u32 count, then
    /// per point f64 x, f64 y, f64 spiral angle and the expected byte, all little-endian. Returns the mismatches.
    /// </summary>
    public int Check(string path)
    {
        byte[] data = File.ReadAllBytes(path);
        if (data.Length < PointHeaderBytes || !data.AsSpan(0, 5).SequenceEqual("HBFPP"u8))
            throw new InvalidDataException("Not a points file.");
        long count = U32(data, 5);
        if (count == 0 || data.Length != PointHeaderBytes + count * PointBytes)
            throw new InvalidDataException("The points file is empty or its length is wrong.");

        int mismatches = 0;
        for (long k = 0; k < count; k++)
        {
            ReadOnlySpan<byte> point = data.AsSpan((int)(PointHeaderBytes + k * PointBytes), PointBytes);
            double x = F64(point, 0), y = F64(point, 8), theta = F64(point, 16);
            byte got = ByteAt(new DvdCodewordSample(x, y, 0, theta));
            if (got == point[24]) continue;
            if (mismatches++ < 10)
                Console.WriteLine($"Point {k}: x {x:R}, y {y:R}, angle {theta:R}: expected {point[24]:X2}, got {got:X2}");
        }
        Console.WriteLine($"{count} points checked, {mismatches} mismatches.");
        return mismatches;
    }

    public string Describe(DvdGeometry g)
    {
        var lines = new List<string>
        {
            "FULL PARALLAX - KEY (experimental)",
            $"Disc layout preset: {g.Name} ({g.Id}), {g.SectorText}, channel bit {g.BitNm} nm",
            "",
            "Question: does this disc change with both left/right and up/down head movement?",
            "",
            $"Lamp {_lampMm / 10:0.#} cm straight above the hole, eye about {_eyeMm / 10:0.#} cm above the disc,",
            $"designed for {_wavelengthUm * 1000:0} nm light.",
            "What each zone shows and how to look at it is in the note of the recipe that made the atlas (gate.txt).",
            "",
            "Positions: angle 0 is 6 o'clock, 90 is 3 o'clock. x is to the right, y is toward you, in mm from the hole.",
        };
        foreach (Patch p in _patches)
            lines.Add($"Patch: radius {p.RIn:0.0} to {p.ROut:0.0} mm, angle {p.ClockDeg:0.#} +/- {p.HalfDeg:0.#} deg, "
                + $"aimed at ({p.Ex:0.#}, {p.Ey:0.#})" + ((p.Flags & RandomPerTurn) != 0 ? ", random phase per turn" : ""));
        foreach (Block b in _blocks)
            lines.Add($"Block: x {b.X0:0.0} to {b.X0 + b.Nx * b.Cell:0.0}, y {b.Y0:0.0} to {b.Y0 + b.Ny * b.Cell:0.0} mm, "
                + $"{b.Codes.Length / (_n * _n)} lit cells of {b.Cell:0.0##} mm");
        return string.Join(Environment.NewLine, lines);
    }

    private static double F64(ReadOnlySpan<byte> data, int at) => BinaryPrimitives.ReadDoubleLittleEndian(data[at..]);

    private static uint U32(ReadOnlySpan<byte> data, int at) => BinaryPrimitives.ReadUInt32LittleEndian(data[at..]);

    /// <summary>Takes pieces of the file in order, and refuses to read past its end.</summary>
    private sealed class Cursor(byte[] data)
    {
        private int _at;

        public ReadOnlySpan<byte> Take(long size)
        {
            if (size > data.Length - _at) throw new InvalidDataException("The atlas file is cut short.");
            ReadOnlySpan<byte> piece = data.AsSpan(_at, (int)size);
            _at += (int)size;
            return piece;
        }

        public bool AtEnd => _at == data.Length;
    }
}
