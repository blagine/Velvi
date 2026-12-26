// Compile with build.ps1 using the built-in Windows .NET Framework compiler.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Velvi Setup")]
[assembly: AssemblyProduct("Velvi")]
[assembly: AssemblyVersion("1.3.0.0")]

sealed class Meter : Control
{
    readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer { Interval = 32 };
    double value;
    int offset;

    public Meter()
    {
        DoubleBuffered = true;
        timer.Tick += delegate { offset = (offset + 5) % (Width * 2); Invalidate(); };
    }

    public void Set(double fraction)
    {
        value = fraction;
        timer.Enabled = fraction < 0;
        Invalidate();
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) timer.Dispose();
        base.Dispose(disposing);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
        using (var pen = new Pen(Color.FromArgb(53, 62, 82), Height - 1))
        {
            pen.StartCap = pen.EndCap = System.Drawing.Drawing2D.LineCap.Round;
            float r = Height / 2f;
            g.DrawLine(pen, r, r, Width - r, r);
            pen.Color = ForeColor;
            if (value < 0) {
                float x = Math.Abs(offset - Width) * 0.72f;
                g.DrawLine(pen, r + x, r, Width * 0.28f - r + x, r);
            } else if (value > 0) {
                g.DrawLine(pen, r, r, r + (Width - Height) * (float)Math.Min(value, 1), r);
            }
        }
    }
}

sealed class Setup : Form
{
    const string VersionName = "1.3.0";
    const string Key = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\Velvi";
    const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
    const string UvUrl = "https://github.com/astral-sh/uv/releases/download/0.11.32/uv-x86_64-pc-windows-msvc.zip";
    const string UvHash = "ACFDE570451CFDB8689FA159A138EE805BA4E241C466432750302C86254B0984";
    readonly bool test;
    readonly string root, program, python, pythonw, launcher, desktop, menu, log, setupFile;
    readonly Label title = new Label(), detail = new Label(), note = new Label();
    readonly Meter overall = new Meter(), progress = new Meter();
    readonly Label count = new Label(), stats = new Label(), percent = new Label();
    readonly Stopwatch elapsed = new Stopwatch();
    readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer { Interval = 500 };
    int step;
    int lastPreview;
    const int Steps = 9;
    readonly Button action = new Button();
    readonly object logLock = new object();
    int result = 1;
    bool working;

    [STAThread]
    static int Main(string[] args)
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        bool fresh;
        using (var mutex = new Mutex(true, @"Local\VelviSetup", out fresh))
        {
            if (!fresh) { MessageBox.Show("Velvi Setup is already running."); return 1; }
            try
            {
                if (!Environment.Is64BitOperatingSystem) throw new Exception("Velvi requires 64-bit Windows.");
                bool test = args.Length == 1 && args[0] == "--test";
                using (var form = new Setup(test))
                {
                    if (args.Length == 1 && args[0] == "--uninstall") return form.Uninstall();
                    Application.Run(form);
                    return form.result;
                }
            }
            catch (Exception ex) { MessageBox.Show(ex.Message, "Velvi Setup"); return 1; }
        }
    }

    Setup(bool verify)
    {
        test = verify;
        root = test ? Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "Velvi test") :
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Velvi");
        program = Path.Combine(root, "program", VersionName);
        python = Path.Combine(program, @"env\Scripts\python.exe");
        pythonw = Path.Combine(program, @"env\Scripts\pythonw.exe");
        launcher = Path.Combine(program, "launch_velvi.pyw");
        log = Path.Combine(root, "setup.log");
        setupFile = Path.Combine(root, "VelviSetup.exe");
        desktop = Path.Combine(test ? root : Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Velvi.lnk");
        menu = Path.Combine(test ? root : Environment.GetFolderPath(Environment.SpecialFolder.Programs), test ? "Menu.lnk" : "Velvi.lnk");

        Text = "Velvi Setup";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        SuspendLayout();
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(506, 318);
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        BackColor = Color.FromArgb(22, 25, 35);
        ForeColor = Color.White;
        Font = new Font("Segoe UI", 10);
        var logo = new PictureBox { Image = new Icon(Icon, 48, 48).ToBitmap(), SizeMode = PictureBoxSizeMode.Zoom };
        logo.SetBounds(25, 22, 45, 45);
        title.SetBounds(82, 26, 264, 42);
        title.Font = new Font("Segoe UI", 18, FontStyle.Bold);
        title.Text = "Installing Velvi";
        count.SetBounds(348, 33, 130, 29);
        count.TextAlign = ContentAlignment.MiddleRight;
        count.ForeColor = Color.FromArgb(163, 186, 233);
        overall.SetBounds(30, 85, 446, 6);
        overall.ForeColor = Color.FromArgb(111, 135, 235);
        detail.SetBounds(28, 120, 378, 31);
        detail.Font = new Font("Segoe UI", 11, FontStyle.Bold);
        detail.AutoEllipsis = true;
        percent.SetBounds(410, 120, 68, 24);
        percent.TextAlign = ContentAlignment.MiddleRight;
        percent.ForeColor = Color.FromArgb(104, 198, 255);
        progress.SetBounds(30, 160, 446, 10);
        progress.ForeColor = Color.FromArgb(3, 160, 240);
        stats.SetBounds(28, 181, 448, 28);
        stats.AutoEllipsis = true;
        stats.ForeColor = Color.FromArgb(175, 199, 235);
        note.SetBounds(28, 227, 450, 80);
        note.ForeColor = Color.FromArgb(160, 174, 199);
        note.Text = "Stay online during setup. Velvi will open automatically and add a desktop shortcut.";
        action.SetBounds(346, 264, 130, 36);
        action.BackColor = Color.FromArgb(75, 101, 204);
        action.FlatStyle = FlatStyle.Flat;
        action.FlatAppearance.BorderSize = 0;
        action.Visible = false;
        action.Click += delegate { Close(); };
        Controls.AddRange(new Control[] { logo, count, title, detail, overall, progress, percent, stats, note, action });
        ResumeLayout(false);
        timer.Tick += delegate {
            percent.Text = String.Format("{0}:{1:00}", (int)elapsed.Elapsed.TotalMinutes, elapsed.Elapsed.Seconds);
        };
        Disposed += delegate { timer.Dispose(); };
        if (test) { ShowInTaskbar = false; Opacity = 0; }
        FormClosing += delegate(object s, FormClosingEventArgs e) {
            if (working && e.CloseReason == CloseReason.UserClosing) e.Cancel = true;
        };
        Shown += delegate {
            // WinForms scales text controls differently from the painted meters.
            // Keep their right edges aligned after Windows applies display scaling.
            foreach (Control c in new Control[] { count, stats, percent, note, action })
                c.Width = progress.Right - c.Left;
            detail.Width = percent.Left - detail.Left;
            percent.Top = detail.Top;
            percent.Height = detail.Height;
            detail.TextAlign = ContentAlignment.MiddleLeft;
            count.Top = title.Top;
            count.Height = title.Height;
            title.TextAlign = ContentAlignment.MiddleLeft;
            working = true;
            ThreadPool.QueueUserWorkItem(delegate {
                Exception failure = null;
                try { Install(); }
                catch (Exception ex) { failure = ex; try { Log(ex.ToString()); } catch {} }
                BeginInvoke((Action)delegate { Finish(failure); });
            });
        };
    }

    void Log(string line)
    {
        lock (logLock) File.AppendAllText(log, line + Environment.NewLine);
    }

    void Status(string line)
    {
        Log(line);
        BeginInvoke((Action)delegate {
            step++;
            count.Text = "Step " + step + " of " + Steps;
            overall.Set((step - 1.0) / Steps);
            detail.Text = line;
            elapsed.Restart();
            timer.Start();
            progress.Set(-1);
            stats.Text = "Working…";
            percent.Text = "";
        });
    }

    void Activity(string message)
    {
        BeginInvoke((Action)delegate {
            stats.Text = message;
            progress.Set(-1);
            timer.Start();
            percent.Text = "";
        });
    }

    void Bytes(long received, long total, long rate)
    {
        if (total <= 0) return;
        BeginInvoke((Action)delegate {
            double fraction = Math.Min(1, received / (double)total);
            timer.Stop();
            progress.Set(fraction);
            overall.Set((step - 1 + fraction) / Steps);
            percent.Text = Math.Floor(fraction * 100) + "%";
            stats.Text = String.Format("{0:N1} of {1:N1} MB   ·   {2:N1} MB/s",
                received / 1e6, total / 1e6, rate / 1e6);
            if (test && fraction >= 0.4 && step != lastPreview) {
                lastPreview = step;
                using (var image = new Bitmap(Width, Height)) {
                    DrawToBitmap(image, new Rectangle(0, 0, Width, Height));
                    image.Save(Path.Combine(root, "progress-" + step + ".png"));
                }
            }
        });
    }

    void Finish(Exception failure)
    {
        working = false;
        timer.Stop();
        result = failure == null ? 0 : 1;
        progress.Set(failure == null ? 1 : 0);
        overall.Set(failure == null ? 1 : (step - 1.0) / Steps);
        percent.Text = "";
        count.Text = failure == null ? "Complete" : "Try again";
        stats.Text = failure == null ? "MB5 reads a selection. MB4 pauses or resumes." : detail.Text;
        detail.Width = progress.Width;
        title.Text = failure == null ? "Velvi is installed" : "Setup paused";
        detail.Text = failure == null ? "Your reader is ready" :
            (failure.Message.Length <= 46 ? failure.Message : "Setup could not complete this step.");
        note.Text = failure == null ? "Right-click the blue tray icon and choose Getting started to hear a sample." :
            "Close Velvi, check your connection and run setup again.";
        note.Height = action.Top - note.Top;
        action.Text = "Close";
        action.Visible = true;
        if (failure != null && File.Exists(log)) {
            var link = new LinkLabel { Text = "Open setup log", LinkColor = Color.LightSkyBlue };
            link.SetBounds(note.Left, action.Top, action.Width * 2, action.Height);
            link.LinkClicked += delegate { Process.Start("notepad.exe", Quote(log)); };
            Controls.Add(link);
        }
        if (test) {
            using (var image = new Bitmap(Width, Height)) {
                DrawToBitmap(image, new Rectangle(0, 0, Width, Height));
                image.Save(Path.Combine(root, "finish.png"));
            }
            Close();
        }
    }

    static string Quote(string s) { return "\"" + s + "\""; }

    void Output(object sender, DataReceivedEventArgs e)
    {
        if (e.Data == null) return;
        if (e.Data.StartsWith("STEP ")) Status(e.Data.Substring(5));
        else if (e.Data.StartsWith("DETAIL ")) Activity(e.Data.Substring(7));
        else if (e.Data.StartsWith("BYTES ")) {
            var parts = e.Data.Split(' ');
            long loaded, size, speed;
            if (parts.Length == 4 && Int64.TryParse(parts[1], out loaded) && Int64.TryParse(parts[2], out size)
                && Int64.TryParse(parts[3], out speed)) Bytes(loaded, size, speed);
        } else {
            string line = e.Data.Trim();
            if (line.StartsWith("Prepared"))
                Activity("Unpacking packages. This can take a few minutes.");
            else if (line.StartsWith("Download") || line.StartsWith("Installed"))
                Activity(line);
            Log(e.Data);
        }
    }

    void Run(string tool, string arguments)
    {
        var start = new ProcessStartInfo(tool, arguments) {
            WorkingDirectory = program, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
        };
        var env = start.EnvironmentVariables;
        foreach (string key in env.Keys.Cast<string>().ToArray())
            if (key.StartsWith("UV_") || key.StartsWith("PIP_") || key == "PYTHONPATH" || key == "PYTHONHOME" || key == "VIRTUAL_ENV") env.Remove(key);
        env["UV_PYTHON_INSTALL_DIR"] = Path.Combine(program, "python");
        env["UV_HTTP_TIMEOUT"] = "180";
        env["UV_LINK_MODE"] = "copy";
        env["UV_NO_PROGRESS"] = "1";
        env["UV_NO_CACHE"] = "1";
        if (test) {
            env["LOCALAPPDATA"] = Path.Combine(root, "Local");
            env["TORCH_HOME"] = Path.Combine(root, "torch");
            env["HF_HOME"] = Path.Combine(root, "hf");
            env["VELVET_MODELS_DIR"] = Path.Combine(root, "models");
        }
        using (var p = new Process { StartInfo = start })
        {
            p.OutputDataReceived += Output;
            p.ErrorDataReceived += Output;
            p.Start();
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
            p.WaitForExit();
            if (p.ExitCode != 0) throw new Exception(Path.GetFileName(tool) + " failed with exit code " + p.ExitCode);
        }
    }

    void GetUv(string destination)
    {
        ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
        using (var client = new WebClient())
        using (var sha = SHA256.Create())
        {
            client.Headers[HttpRequestHeader.UserAgent] = "VelviSetup/" + VersionName;
            byte[] bytes;
            using (var source = client.OpenRead(UvUrl))
            using (var output = new MemoryStream())
            {
                long total;
                Int64.TryParse(client.ResponseHeaders["Content-Length"], out total);
                var clock = Stopwatch.StartNew();
                long last = 0;
                var buffer = new byte[131072];
                int n;
                while ((n = source.Read(buffer, 0, buffer.Length)) > 0) {
                    output.Write(buffer, 0, n);
                    if (clock.ElapsedMilliseconds - last > 125 || output.Length == total) {
                        last = clock.ElapsedMilliseconds;
                        Bytes(output.Length, total, output.Length * 1000 / Math.Max(1, last));
                    }
                }
                bytes = output.ToArray();
            }
            if (BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-", "") != UvHash)
                throw new InvalidDataException("Package manager checksum mismatch.");
            using (var archive = new ZipArchive(new MemoryStream(bytes)))
                archive.GetEntry("uv.exe").ExtractToFile(destination, true);
        }
    }

    void Shortcut(string path)
    {
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        dynamic link = shell.CreateShortcut(path);
        link.TargetPath = pythonw;
        link.Arguments = Quote(launcher);
        link.WorkingDirectory = program;
        link.Description = "Velvi read-aloud player";
        link.IconLocation = setupFile + ",0";
        link.Save();
        if (!File.Exists(path)) throw new IOException("Could not create " + path);
    }

    static bool Running()
    {
        Mutex handle;
        if (!Mutex.TryOpenExisting(@"Global\Velvi_SingleInstance_v1", out handle)) return false;
        handle.Dispose();
        return true;
    }

    void Install()
    {
        Directory.CreateDirectory(program);
        File.WriteAllText(log, "Velvi " + VersionName + Environment.NewLine);
        if (!test && Running()) throw new Exception("Quit Velvi from the tray before installing.");
        Status("Unpacking Velvi " + VersionName);
        using (var zip = new ZipArchive(Assembly.GetExecutingAssembly().GetManifestResourceStream("payload.zip")))
        {
            foreach (var entry in zip.Entries)
            {
                string path = Path.GetFullPath(Path.Combine(program, entry.FullName));
                if (!path.StartsWith(program + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("Invalid package path.");
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                entry.ExtractToFile(path, true);
            }
        }
        Status("Downloading setup tools");
        string uv = Path.Combine(program, "uv.exe");
        for (int attempt = 1; ; attempt++) {
            try { GetUv(uv); break; }
            catch (Exception ex) {
                if (!(ex is IOException || ex is WebException || ex is InvalidDataException)) throw;
                Log(ex.ToString());
                if (attempt == 3) throw new IOException("Could not download verified setup tools.", ex);
                Activity("Download interrupted. Retrying (" + (attempt + 1) + " of 3)…");
                Thread.Sleep(attempt * 2000);
            }
        }
        Status("Preparing Python 3.12");
        Run(uv, "--no-config venv --managed-python --python 3.12.13 --allow-existing env");
        Status("Installing reader packages");
        Run(uv, @"--no-config pip install --python env\Scripts\python.exe --no-deps --require-hashes -r windows.lock");
        Activity("Checking installed packages…");
        Run(uv, @"--no-config pip check --python env\Scripts\python.exe");
        Run(python, "-E -s -X utf8 -u prepare.py");
        File.Delete(uv);
        Status("Creating shortcuts");
        if (!String.Equals(Application.ExecutablePath, setupFile, StringComparison.OrdinalIgnoreCase))
            File.Copy(Application.ExecutablePath, setupFile, true);
        Shortcut(desktop);
        Shortcut(menu);
        if (!test)
        {
            using (var key = Registry.CurrentUser.CreateSubKey(Key))
            {
                key.SetValue("DisplayName", "Velvi");
                key.SetValue("DisplayVersion", VersionName);
                key.SetValue("DisplayIcon", setupFile);
                key.SetValue("InstallLocation", program);
                key.SetValue("UninstallString", Quote(setupFile) + " --uninstall");
                key.SetValue("NoModify", 1);
                key.SetValue("NoRepair", 1);
            }
            Process.Start(new ProcessStartInfo(pythonw, Quote(launcher)) { WorkingDirectory = program, UseShellExecute = false });
        }
        Log("Installation complete.");
    }

    int Uninstall()
    {
        if (Running()) { MessageBox.Show("Quit Velvi from the tray first."); return 1; }
        if (MessageBox.Show("Uninstall Velvi? Your settings, voices and cached models will be kept.",
            "Velvi", MessageBoxButtons.YesNo) != DialogResult.Yes) return 1;
        using (var key = Registry.CurrentUser.OpenSubKey(RunKey, true))
            if (key != null && String.Equals(key.GetValue("Velvi") as string, Quote(pythonw) + " " + Quote(launcher),
                StringComparison.OrdinalIgnoreCase)) key.DeleteValue("Velvi", false);
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        foreach (var path in new[] {desktop, menu})
            if (File.Exists(path) && String.Equals((string)shell.CreateShortcut(path).TargetPath, pythonw,
                StringComparison.OrdinalIgnoreCase)) File.Delete(path);
        // Remove only our private, versioned install tree. Never traverse a redirected folder.
        if (Directory.Exists(program))
        {
            if (!File.Exists(launcher) || !File.Exists(Path.Combine(program, "windows.lock")) ||
                new DirectoryInfo(program).Attributes.HasFlag(FileAttributes.ReparsePoint) ||
                Directory.GetParent(program).Attributes.HasFlag(FileAttributes.ReparsePoint))
                throw new IOException("Unexpected installation folder. No files removed.");
            Directory.Delete(program, true);
        }
        Registry.CurrentUser.DeleteSubKey(Key, false);
        MessageBox.Show("Velvi was removed. The setup file and your data remain in " + root);
        return 0;
    }
}
