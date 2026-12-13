// HoloBurn change to HoloStudio3D (https://github.com/drewmedina55-ux/HoloStudio3D, GPL-3.0-or-later).
// This file is licensed GPL-3.0-or-later, not MIT. See NOTICE.md. Modified: 2026-12-11.
namespace Disc3DLab;

internal static class LabWindow
{
    public static int Run(LabEngine engine)
    {
        Console.Error.WriteLine("HoloStudio3D Linux CLI: pass a subcommand (run with --help).");
        return 1;
    }
}
