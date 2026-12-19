using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

// Native, windowless launcher for the local Hex Assistant.
// It uses the base Python named in pyvenv.cfg, never the Low Integrity venv
// launcher stubs, so the tray icon can register with the normal desktop taskbar.
internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            string exeDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\', '/');
            string[] candidates = new string[]
            {
                Path.Combine(exeDir, @"ai\lol"),
                exeDir,
                Path.Combine(exeDir, "lol"),
                Path.GetFullPath(Path.Combine(exeDir, ".."))
            };
            string root = null;
            foreach (string candidate in candidates)
            {
                if (File.Exists(Path.Combine(candidate, "run_assistant.py")) &&
                    File.Exists(Path.Combine(candidate, ".venv", "pyvenv.cfg")))
                {
                    root = candidate;
                    break;
                }
            }
            if (root == null)
            {
                MessageBox.Show(
                    "\u672a\u627e\u5230\u6d77\u514b\u65af\u52a9\u624b\u7684\u5b89\u88c5\u76ee\u5f55\u3002\n\n" +
                    "\u8bf7\u5c06\u672c EXE \u653e\u5728\u9879\u76ee\u6839\u76ee\u5f55\uff0c\n" +
                    "\u6216\u653e\u5728\u5305\u542b ai\\lol \u7684\u4e0a\u7ea7\u76ee\u5f55\u3002",
                    "\u6d77\u514b\u65af\u52a9\u624b", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }

            string pidFile = Path.Combine(root, @"logs\assistant.pid");
            if (File.Exists(pidFile))
            {
                int oldPid;
                if (int.TryParse(File.ReadAllText(pidFile).Trim(), out oldPid) && oldPid > 0)
                {
                    try
                    {
                        Process old = Process.GetProcessById(oldPid);
                        if (!old.HasExited)
                        {
                            MessageBox.Show(
                                "\u6d77\u514b\u65af\u52a9\u624b\u5df2\u5728\u8fd0\u884c\u3002\n\n" +
                                "\u5b83\u5728\u4efb\u52a1\u680f\u53f3\u4e0b\u89d2\u7684\u7cfb\u7edf\u6258\u76d8\u91cc\uff08\u53ef\u80fd\u5728 ^ \u5c55\u5f00\u9762\u677f\uff09\u3002",
                                "\u6d77\u514b\u65af\u52a9\u624b", MessageBoxButtons.OK, MessageBoxIcon.Information);
                            return 0;
                        }
                    }
                    catch (ArgumentException)
                    {
                        // Stale pid: fall through and start a fresh instance.
                    }
                }
            }

            string home = null;
            foreach (string line in File.ReadAllLines(Path.Combine(root, @".venv\pyvenv.cfg")))
            {
                if (line.TrimStart().StartsWith("home", StringComparison.OrdinalIgnoreCase))
                {
                    int eq = line.IndexOf('=');
                    if (eq >= 0)
                    {
                        home = line.Substring(eq + 1).Trim();
                        break;
                    }
                }
            }
            if (String.IsNullOrEmpty(home))
            {
                throw new InvalidOperationException("pyvenv.cfg does not contain a Python home directory.");
            }
            string pythonw = Path.Combine(home, "pythonw.exe");
            string script = Path.Combine(root, "run_assistant.py");
            if (!File.Exists(pythonw))
            {
                throw new FileNotFoundException("Base Python interpreter not found.", pythonw);
            }
            ProcessStartInfo start = new ProcessStartInfo();
            start.FileName = pythonw;
            start.Arguments = "\"" + script + "\"";
            start.WorkingDirectory = root;
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            Process.Start(start);
            return 0;
        }
        catch (Exception ex)
        {
            MessageBox.Show(
                "\u6d77\u514b\u65af\u52a9\u624b\u542f\u52a8\u5931\u8d25\uff1a\n" + ex.Message,
                "\u6d77\u514b\u65af\u52a9\u624b", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
