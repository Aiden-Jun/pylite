// PyLite.exe: unpacks PyLite and its own copy of Python the first time, then starts them.
using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;

static class Launcher
{
    static int Main(string[] args)
    {
        Console.Title = "PyLite";
        try
        {
            string folder = Unpack();
            // Ctrl+C reaches PyLite too. Wait for it to finish instead of quitting first.
            Console.CancelKeyPress += delegate(object sender, ConsoleCancelEventArgs e) { e.Cancel = true; };
            var start = new ProcessStartInfo(Path.Combine(folder, "python", "python.exe"));
            var line = new StringBuilder(Quote(Path.Combine(folder, "main.py")));
            foreach (string arg in args) line.Append(' ').Append(Quote(arg));
            start.Arguments = line.ToString();
            start.UseShellExecute = false;
            // Settings for some other Python would break ours.
            start.EnvironmentVariables.Remove("PYTHONHOME");
            start.EnvironmentVariables.Remove("PYTHONPATH");
            int code;
            using (Process process = Process.Start(start))
            {
                process.WaitForExit();
                code = process.ExitCode;
            }
            if (code != 0) Pause();
            return code;
        }
        catch (Exception error)
        {
            Console.Error.WriteLine("PyLite couldn't start: " + error.Message);
            Pause();
            return 1;
        }
    }

    static string Unpack()
    {
        Assembly me = Assembly.GetExecutingAssembly();
        // Every build has a new id, so a new PyLite.exe never runs old files.
        string id = me.ManifestModule.ModuleVersionId.ToString("N").Substring(0, 8);
        string home = Path.Combine(Environment.GetFolderPath(
            Environment.SpecialFolder.LocalApplicationData), "PyLite");
        string folder = Path.Combine(home, me.GetName().Version.ToString(3) + "-" + id);
        if (Directory.Exists(folder)) return folder;

        Console.WriteLine("Getting PyLite ready. This only happens the first time...");
        // Unpack next to the real place and rename, so a half-finished copy is never used.
        string partial = folder + "." + Process.GetCurrentProcess().Id + ".partial";
        Directory.CreateDirectory(partial);
        using (Stream data = me.GetManifestResourceStream("payload.zip"))
        using (var zip = new ZipArchive(data, ZipArchiveMode.Read))
            zip.ExtractToDirectory(partial);
        // Virus scanners can hold new files open for a moment.
        for (int attempt = 0; ; attempt++)
        {
            try { Directory.Move(partial, folder); return folder; }
            catch (Exception)
            {
                if (Directory.Exists(folder)) return folder;
                if (attempt == 20) throw;
                System.Threading.Thread.Sleep(250);
            }
        }
    }

    // The quoting rules Windows programs use to split their command line.
    static string Quote(string arg)
    {
        var text = new StringBuilder("\"");
        int slashes = 0;
        foreach (char c in arg)
        {
            if (c == '\\') { slashes++; continue; }
            text.Append('\\', c == '"' ? slashes * 2 + 1 : slashes).Append(c);
            slashes = 0;
        }
        return text.Append('\\', slashes * 2).Append('"').ToString();
    }

    static void Pause()
    {
        if (Console.IsInputRedirected) return;
        Console.WriteLine("\nPress Enter to close this window.");
        Console.ReadLine();
    }
}
