// JarvisLauncher.cs - tiny GUI launcher for Jarvis (main.py next to this exe).
//
// Compiled to Jarvis.exe by tools/build_launcher.py (csc.exe from .NET Framework 4.x).
// Double-click Jarvis.exe to start Jarvis with no console window. Python's console
// output is captured in logs\jarvis_console.log. Right-click the capsule -> Quit
// Jarvis to stop it; the launcher then exits too.
//
// Environment overrides:
//   JARVIS_PYTHON   full path to the python.exe / pythonw.exe to use.

using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

static class JarvisLauncher
{
    const string MutexName = @"Local\JarvisLauncherExe";
    static readonly object LogLock = new object();
    static string _logPath;
    static string _root;

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern int MessageBoxW(IntPtr hWnd, string text, string caption, uint type);

    delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")]
    static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern int GetClassNameW(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);

    [DllImport("user32.dll")]
    static extern bool IsWindowVisible(IntPtr hWnd);

    [STAThread]
    static int Main(string[] args)
    {
        _root = AppDomain.CurrentDomain.BaseDirectory;

        bool createdNew;
        using (Mutex mutex = new Mutex(true, MutexName, out createdNew))
        {
            if (!createdNew || IsJarvisRunning())
            {
                MessageBoxW(IntPtr.Zero,
                    "Jarvis is already running.\n\nPress Ctrl+Alt+J to talk to Jarvis, or right-click the golden capsule to quit.",
                    "Jarvis", 0x40);
                return 0;
            }

            string mainPy = Path.Combine(_root, "main.py");
            if (!File.Exists(mainPy))
            {
                MessageBoxW(IntPtr.Zero,
                    "main.py was not found next to Jarvis.exe.\n\nKeep Jarvis.exe in the Jarvis project folder (for example D:\\Projects\\Jarvis).",
                    "Jarvis", 0x10);
                return 1;
            }

            string python = FindPython();
            if (python == null)
            {
                MessageBoxW(IntPtr.Zero,
                    "Python could not be found.\n\nInstall Python 3.14 from python.org (with the py launcher), or set the JARVIS_PYTHON environment variable to your python.exe path.",
                    "Jarvis", 0x10);
                return 1;
            }

            string logsDir = Path.Combine(_root, "logs");
            try { Directory.CreateDirectory(logsDir); } catch { }
            _logPath = Path.Combine(logsDir, "jarvis_console.log");
            RotateLog();

            StringBuilder argLine = new StringBuilder();
            argLine.Append(QuoteArg(mainPy));
            if (args != null)
            {
                for (int i = 0; i < args.Length; i++)
                {
                    argLine.Append(' ');
                    argLine.Append(QuoteArg(args[i]));
                }
            }

            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = python;
            psi.Arguments = argLine.ToString();
            psi.WorkingDirectory = _root;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = new UTF8Encoding(false);
            psi.StandardErrorEncoding = new UTF8Encoding(false);
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";
            psi.EnvironmentVariables["PYTHONUNBUFFERED"] = "1";

            Log("===== Jarvis launched " + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " =====");
            Log("python: " + python);
            Log("command: " + python + " " + argLine.ToString());

            DateTime started = DateTime.Now;
            try
            {
                using (Process p = new Process())
                {
                    p.StartInfo = psi;
                    p.OutputDataReceived += delegate(object s, DataReceivedEventArgs e)
                    {
                        if (e.Data != null) Log(e.Data);
                    };
                    p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e)
                    {
                        if (e.Data != null) Log("[stderr] " + e.Data);
                    };

                    if (!p.Start())
                    {
                        Log("ERROR: Process.Start returned false");
                        MessageBoxW(IntPtr.Zero, "Could not start Jarvis.\n\nDetails: logs\\jarvis_console.log", "Jarvis", 0x10);
                        return 1;
                    }

                    p.BeginOutputReadLine();
                    p.BeginErrorReadLine();
                    p.WaitForExit();
                    int code = p.ExitCode;
                    double elapsed = (DateTime.Now - started).TotalSeconds;
                    Log("===== Jarvis exited (code " + code + ", " + elapsed.ToString("0.0") + " s) " + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " =====");

                    // Only pop up for failures that happen during startup (bad config, missing package...).
                    if (code != 0 && elapsed < 10.0)
                    {
                        MessageBoxW(IntPtr.Zero,
                            "Jarvis exited during startup (code " + code + ").\n\nSee logs\\jarvis_console.log for details.",
                            "Jarvis", 0x30);
                    }
                    return code;
                }
            }
            catch (Exception ex)
            {
                Log("ERROR starting Jarvis: " + ex);
                MessageBoxW(IntPtr.Zero,
                    "Could not start Jarvis.\n\n" + ex.Message + "\n\nDetails: logs\\jarvis_console.log",
                    "Jarvis", 0x10);
                return 1;
            }
        }
    }

    // ------------------------------------------------------------------
    // Python discovery
    // ------------------------------------------------------------------
    static string FindPython()
    {
        // 1) explicit override
        string env = Environment.GetEnvironmentVariable("JARVIS_PYTHON");
        if (!string.IsNullOrEmpty(env) && File.Exists(env)) return PreferWindowless(env);

        // 2) Windows py launcher: py -3 (same interpreter the README uses)
        try
        {
            ProcessStartInfo psi = new ProcessStartInfo("py", "-3 -c \"import sys; print(sys.executable)\"");
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            using (Process p = Process.Start(psi))
            {
                string output = p.StandardOutput.ReadToEnd();
                p.WaitForExit(5000);
                if (output != null)
                {
                    string[] parts = output.Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
                    foreach (string raw in parts)
                    {
                        string candidate = raw.Trim();
                        if (candidate.Length > 0 && File.Exists(candidate)) return PreferWindowless(candidate);
                    }
                }
            }
        }
        catch { }

        // 3) standard per-user Python install locations
        string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string[] defaults = new string[]
        {
            Path.Combine(local, @"Programs\Python\Python314\pythonw.exe"),
            Path.Combine(local, @"Programs\Python\Python314\python.exe"),
            Path.Combine(local, @"Programs\Python\Python313\pythonw.exe"),
            Path.Combine(local, @"Programs\Python\Python313\python.exe")
        };
        for (int i = 0; i < defaults.Length; i++)
        {
            if (File.Exists(defaults[i])) return defaults[i];
        }

        // 4) PATH
        string pathVar = Environment.GetEnvironmentVariable("PATH") ?? "";
        string[] dirs = pathVar.Split(';');
        for (int i = 0; i < dirs.Length; i++)
        {
            string d = dirs[i].Trim().Trim('"');
            if (d.Length == 0) continue;
            try
            {
                string pw = Path.Combine(d, "pythonw.exe");
                if (File.Exists(pw)) return pw;
                string pe = Path.Combine(d, "python.exe");
                if (File.Exists(pe)) return pe;
            }
            catch { }
        }
        return null;
    }

    static string PreferWindowless(string exe)
    {
        try
        {
            string dir = Path.GetDirectoryName(exe);
            string name = Path.GetFileName(exe);
            if (string.Equals(name, "python.exe", StringComparison.OrdinalIgnoreCase))
            {
                string pw = Path.Combine(dir, "pythonw.exe");
                if (File.Exists(pw)) return pw;
            }
        }
        catch { }
        return exe;
    }

    // True when a running Jarvis capsule window is already on the desktop
    // (covers instances started from start_jarvis.vbs, which have no mutex).
    static bool IsJarvisRunning()
    {
        bool found = false;
        EnumWindows(delegate(IntPtr hWnd, IntPtr lParam)
        {
            if (!IsWindowVisible(hWnd)) return true;
            StringBuilder sb = new StringBuilder(128);
            if (GetClassNameW(hWnd, sb, sb.Capacity) > 0)
            {
                if (sb.ToString().StartsWith("JarvisHolo_", StringComparison.Ordinal))
                {
                    found = true;
                    return false;
                }
            }
            return true;
        }, IntPtr.Zero);
        return found;
    }

    // ------------------------------------------------------------------
    // Logging
    // ------------------------------------------------------------------
    static void RotateLog()
    {
        try
        {
            if (!File.Exists(_logPath)) return;
            FileInfo fi = new FileInfo(_logPath);
            if (fi.Length > 2 * 1024 * 1024)
            {
                string prev = Path.Combine(Path.GetDirectoryName(_logPath), "jarvis_console.prev.log");
                if (File.Exists(prev)) File.Delete(prev);
                File.Move(_logPath, prev);
            }
        }
        catch { }
    }

    static void Log(string line)
    {
        if (string.IsNullOrEmpty(_logPath)) return;
        lock (LogLock)
        {
            try
            {
                File.AppendAllText(_logPath,
                    DateTime.Now.ToString("HH:mm:ss") + " " + line + Environment.NewLine,
                    new UTF8Encoding(false));
            }
            catch { }
        }
    }

    // ------------------------------------------------------------------
    // Windows command-line quoting for forwarded arguments
    // ------------------------------------------------------------------
    static string QuoteArg(string arg)
    {
        if (arg == null) arg = "";
        if (arg.Length > 0 && arg.IndexOfAny(new char[] { ' ', '\t', '\n', '\v', '"' }) < 0) return arg;

        StringBuilder sb = new StringBuilder();
        sb.Append('"');
        int backslashes = 0;
        for (int i = 0; i < arg.Length; i++)
        {
            char c = arg[i];
            if (c == '\\')
            {
                backslashes++;
                continue;
            }
            if (c == '"')
            {
                sb.Append('\\', backslashes * 2 + 1);
                backslashes = 0;
                sb.Append('"');
                continue;
            }
            if (backslashes > 0)
            {
                sb.Append('\\', backslashes);
                backslashes = 0;
            }
            sb.Append(c);
        }
        if (backslashes > 0) sb.Append('\\', backslashes * 2);
        sb.Append('"');
        return sb.ToString();
    }
}
