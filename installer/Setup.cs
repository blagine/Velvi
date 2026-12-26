// Compile with build.ps1 using the built-in Windows .NET Framework compiler.
using System;
using System.Collections.Generic;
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
[assembly: AssemblyVersion("1.5.0.0")]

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

sealed class Stages : Control
{
    static readonly string[] Names = { "Reader", "Speech", "Checks", "Launch" };
    int current;

    public Stages() { DoubleBuffered = true; }

    public void Set(int step)
    {
        current = step <= 4 ? 0 : step <= 7 ? 1 : step == 8 ? 2 : step == 9 ? 3 : 4;
        AccessibleName = current == 4 ? "Setup complete" : Names[current];
        Invalidate();
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
        int gap = Height / 4, width = (Width + gap) / Names.Length;
        for (int i = 0; i < Names.Length; ++i) {
            Color ink = i < current ? Color.FromArgb(128, 145, 255) :
                i == current ? Color.FromArgb(56, 191, 255) : Color.FromArgb(131, 145, 171);
            var bounds = new Rectangle(i * width, 0, width - gap, Height * 2 / 3);
            TextRenderer.DrawText(g, Names[i], Font, bounds, ink, TextFormatFlags.VerticalCenter | TextFormatFlags.NoPadding);
            using (var pen = new Pen(i <= current ? ink : Color.FromArgb(52, 62, 83), Math.Max(3, Height / 10))) {
                pen.StartCap = pen.EndCap = System.Drawing.Drawing2D.LineCap.Round;
                g.DrawLine(pen, bounds.Left + 2, Height - 5, bounds.Right - 2, Height - 5);
            }
        }
    }
}

sealed class Setup : Form
{
    const string VersionName = "1.5.0";
    const string Key = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\Velvi";
    const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
    const string UvUrl = "https://github.com/astral-sh/uv/releases/download/0.11.32/uv-x86_64-pc-windows-msvc.zip";
    const string UvHash = "ACFDE570451CFDB8689FA159A138EE805BA4E241C466432750302C86254B0984";
    readonly bool test, cacheTest, offlineTest;
    readonly string root, program, launcher, desktop, menu, log, setupFile, cache;
    string runtime;
    string python { get { return Path.Combine(runtime, @"env\Scripts\python.exe"); } }
    string pythonw { get { return Path.Combine(runtime, @"env\Scripts\pythonw.exe"); } }
    readonly Label title = new Label(), detail = new Label(), note = new Label();
    readonly Stages overall = new Stages();
    readonly Meter progress = new Meter();
    readonly Label duration = new Label();
    readonly Button viewLog = new Button();
    readonly Label count = new Label(), stats = new Label(), percent = new Label();
    readonly Stopwatch elapsed = new Stopwatch();
    readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer { Interval = 500 };
    int step;
    int lastPreview;
    const int Steps = 9;
    readonly Button action = new Button();
    readonly object logLock = new object();
    readonly List<string> downloads = new List<string>();
    int finishedDownloads;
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
                bool cacheTest = args.Length == 1 && args[0] == "--test-cache";
                bool offlineTest = args.Length == 1 && args[0] == "--test-offline";
                bool test = cacheTest || offlineTest || (args.Length == 1 && args[0] == "--test");
                using (var form = new Setup(test, cacheTest, offlineTest))
                {
                    if (args.Length == 1 && args[0] == "--uninstall") return form.Uninstall();
                    Application.Run(form);
                    return form.result;
                }
            }
            catch (Exception ex) { MessageBox.Show(ex.Message, "Velvi Setup"); return 1; }
        }
    }

    Setup(bool verify, bool cacheOnly, bool offline)
    {
        test = verify;
        cacheTest = cacheOnly;
        offlineTest = offline;
        root = test ? Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "Velvi test") :
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Velvi");
        cache = Path.Combine(root, "setup-cache");
        using (var payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload.zip"))
            program = Path.Combine(root, "program", VersionName + "-" + Digest(payload).Substring(0, 12));
        launcher = Path.Combine(program, "launch_velvi.pyw");
        log = Path.Combine(root, cacheTest ? "cache-test.log" : "setup.log");
        setupFile = Path.Combine(root, "VelviSetup.exe");
        desktop = Path.Combine(test ? root : Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Velvi.lnk");
        menu = Path.Combine(test ? root : Environment.GetFolderPath(Environment.SpecialFolder.Programs), test ? "Menu.lnk" : "Velvi.lnk");

        Text = "Velvi Setup";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        SuspendLayout();
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(552, 410);
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        BackColor = Color.FromArgb(22, 25, 35);
        ForeColor = Color.White;
        Font = new Font("Segoe UI", 10);
        var logo = new PictureBox { Image = new Icon(Icon, 48, 48).ToBitmap(), SizeMode = PictureBoxSizeMode.Zoom };
        logo.SetBounds(26, 23, 46, 46);
        title.SetBounds(84, 25, 285, 42);
        title.Font = new Font("Segoe UI", 18, FontStyle.Bold);
        title.Text = "Installing Velvi";
        count.SetBounds(378, 25, 146, 42);
        count.TextAlign = ContentAlignment.MiddleRight;
        count.ForeColor = Color.FromArgb(163, 186, 233);
        overall.SetBounds(28, 87, 496, 40);
        overall.Font = new Font("Segoe UI", 10, FontStyle.Bold);
        var card = new Panel { BackColor = Color.FromArgb(30, 36, 50) };
        card.SetBounds(28, 147, 496, 123);
        detail.SetBounds(17, 14, 380, 32);
        detail.Font = new Font("Segoe UI", 12, FontStyle.Bold);
        detail.AutoEllipsis = true;
        percent.SetBounds(400, 14, 78, 32);
        percent.Font = new Font("Segoe UI", 11, FontStyle.Bold);
        percent.TextAlign = ContentAlignment.MiddleRight;
        percent.ForeColor = Color.FromArgb(104, 198, 255);
        progress.SetBounds(20, 59, 456, 10);
        progress.ForeColor = Color.FromArgb(3, 160, 240);
        stats.SetBounds(17, 81, 461, 28);
        stats.AutoEllipsis = true;
        stats.ForeColor = Color.FromArgb(175, 199, 235);
        card.Controls.AddRange(new Control[] { detail, progress, percent, stats });
        note.SetBounds(26, 288, 500, 56);
        note.ForeColor = Color.FromArgb(160, 174, 199);
        duration.SetBounds(26, 351, 192, 36);
        duration.TextAlign = ContentAlignment.MiddleLeft;
        duration.ForeColor = count.ForeColor;
        viewLog.SetBounds(240, 351, 140, 36);
        viewLog.FlatStyle = FlatStyle.Flat;
        viewLog.FlatAppearance.BorderSize = 0;
        viewLog.ForeColor = Color.FromArgb(140, 195, 255);
        viewLog.Text = "View setup log";
        viewLog.Click += delegate {
            if (File.Exists(log)) Process.Start("notepad.exe", Quote(log));
        };
        action.SetBounds(394, 351, 130, 36);
        action.BackColor = Color.FromArgb(75, 101, 204);
        action.FlatStyle = FlatStyle.Flat;
        action.FlatAppearance.BorderSize = 0;
        action.Click += delegate {
            if (working) WindowState = FormWindowState.Minimized;
            else if (result != 0) BeginInstall();
            else Close();
        };
        Controls.AddRange(new Control[] { logo, count, title, overall, card, note, duration, viewLog, action });
        ResumeLayout(false);
        timer.Tick += delegate {
            duration.Text = String.Format("Elapsed   {0}:{1:00}", (int)elapsed.Elapsed.TotalMinutes, elapsed.Elapsed.Seconds);
        };
        Disposed += delegate { timer.Dispose(); };
        if (test) { ShowInTaskbar = false; Opacity = 0; }
        FormClosing += delegate(object s, FormClosingEventArgs e) {
            if (working && e.CloseReason == CloseReason.UserClosing) {
                e.Cancel = true;
                WindowState = FormWindowState.Minimized;
            }
        };
        Shown += delegate {
            // WinForms scales text controls differently from the painted meters.
            // Keep their right edges aligned after Windows applies display scaling.
            foreach (Control c in new Control[] { stats, percent })
                c.Width = progress.Right - c.Left;
            foreach (Control c in new Control[] { count, note, action })
                c.Width = overall.Right - c.Left;
            detail.Width = percent.Left - detail.Left;
            percent.Top = detail.Top;
            percent.Height = detail.Height;
            detail.TextAlign = ContentAlignment.MiddleLeft;
            count.Top = title.Top;
            count.Height = title.Height;
            title.TextAlign = ContentAlignment.MiddleLeft;
            BeginInstall();
        };
    }

    void BeginInstall()
    {
        working = true;
        step = lastPreview = finishedDownloads = 0;
        downloads.Clear();
        count.Text = "";
        overall.Set(1);
        viewLog.Enabled = true;
        title.Text = "Installing Velvi";
        detail.Width = percent.Left - detail.Left;
        detail.Text = "Checking your installation";
        note.Text = "Setup checks for reusable packages and models first. With no cached files, it downloads about 1.35 GB.";
        stats.Text = "Looking for existing files…";
        duration.Text = "Elapsed   0:00";
        action.Text = "Minimize";
        action.BackColor = Color.FromArgb(48, 60, 86);
        progress.ForeColor = Color.FromArgb(3, 160, 240);
        progress.Set(-1);
        elapsed.Restart();
        timer.Start();
        ThreadPool.QueueUserWorkItem(delegate {
            Exception failure = null;
            try { Install(); }
            catch (Exception ex) { failure = ex; try { Log(ex.ToString()); } catch {} }
            BeginInvoke((Action)delegate { Finish(failure); });
        });
    }

    void Log(string line)
    {
        lock (logLock) File.AppendAllText(log, line + Environment.NewLine);
    }

    void Status(string line, int number = 0)
    {
        Log(line);
        BeginInvoke((Action)delegate {
            step = number > 0 ? number : step + 1;
            count.Text = "Step " + step + " of " + Steps;
            overall.Set(step);
            detail.Text = line;
            if (step == 2 && line.StartsWith("Preparing"))
                note.Text = "Checking for local setup tools. Completed downloads are saved if you lose connection.";
            if (step == 3) note.Text = "Velvi uses its own Python environment. Your system Python and other apps stay unchanged.";
            if (step == 4) note.Text = "These packages power the reader, audio and highlighting. Setup saves completed downloads for retries.";
            if (step == 5) note.Text = "This model creates speech on your PC. The time estimate is for the current file.";
            if (step == 6) note.Text = "This helps Velvi pronounce numbers, dates and abbreviations naturally.";
            if (step == 7) note.Text = "This model matches the spoken audio to each word on the page.";
            if (step == 8) note.Text = "Checking speech, word timing and Settings before creating your shortcuts.";
            if (step == 9) note.Text = "Velvi will open automatically when setup finishes.";
            progress.Set(-1);
            stats.Text = step == 8 ? "Loading the speech engine…" : "Preparing files…";
            percent.Text = "";
        });
    }

    void Activity(string message)
    {
        BeginInvoke((Action)delegate {
            stats.Text = message;
            bool reused = message.StartsWith("Reusing verified");
            progress.Set(reused ? 1 : -1);
            percent.Text = reused ? "Verified" : "";
        });
    }

    void Bytes(long received, long total, long rate)
    {
        if (total <= 0) return;
        BeginInvoke((Action)delegate {
            double fraction = Math.Min(1, received / (double)total);
            progress.Set(fraction);
            percent.Text = Math.Floor(fraction * 100) + "%";
            stats.Text = String.Format("{0:N1} of {1:N1} MB", received / 1e6, total / 1e6);
            if (rate > 0 && received < total) {
                long seconds = (total - received) / rate;
                stats.Text += rate < 1000000 ? String.Format("   ·   {0:N0} KB/s", rate / 1e3)
                    : String.Format("   ·   {0:N1} MB/s", rate / 1e6);
                stats.Text += seconds >= 60 ? "   ·   ~" + (seconds + 30) / 60 + " min left"
                    : "   ·   <1 min left";
            }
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
        elapsed.Stop();
        result = failure == null ? 0 : 1;
        progress.ForeColor = failure == null ? Color.FromArgb(111, 135, 235) : Color.FromArgb(245, 173, 104);
        progress.Set(failure == null ? 1 : 0);
        overall.Set(failure == null ? Steps + 1 : step);
        percent.Text = "";
        count.Text = failure == null ? "Complete" : "Needs attention";
        stats.Text = failure == null ? "MB5 reads a selection. MB4 pauses or resumes." : detail.Text;
        detail.Width = progress.Width;
        title.Text = failure == null ? "Velvi is installed" : "Setup paused";
        detail.Text = failure == null ? "Your reader is ready" :
            (failure.Message.Length <= 46 ? failure.Message : "Setup could not complete this step.");
        note.Text = failure == null ? "Right-click the blue tray icon and choose Getting started to hear a sample." :
            step == 0 ? "Close Velvi from the system tray, then choose Retry." :
            step == 8 ? "The reader check failed. Close other apps to free memory and retry. See the setup log for details." :
            step == 9 ? "Check access to the desktop and Start menu folders, then retry." :
            "Check your connection and free disk space, then retry. Setup will reuse completed downloads.";
        if (cacheTest && failure == null) {
            title.Text = "Cache verified";
            detail.Text = "Reader packages and models are available";
            stats.Text = "Offline test only";
            note.Text = "Speech and app startup were skipped.";
        }
        action.Text = failure == null ? "Done" : "Retry";
        action.BackColor = Color.FromArgb(75, 101, 204);
        viewLog.Enabled = File.Exists(log);
        if (failure != null && !test) WindowState = FormWindowState.Normal;
        if (test) {
            using (var image = new Bitmap(Width, Height)) {
                DrawToBitmap(image, new Rectangle(0, 0, Width, Height));
                image.Save(Path.Combine(root, cacheTest ? "cache-test.png" : "finish.png"));
            }
            Close();
        }
    }

    static string Quote(string s) { return "\"" + s + "\""; }

    static string Digest(Stream stream)
    {
        using (var sha = SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "");
    }

    void PackageCount(int current, int total, string message)
    {
        if (total <= 0 || current > total) return;
        BeginInvoke((Action)delegate {
            percent.Text = current + "/" + total;
            stats.Text = message;
            progress.Set(current / (double)total);
        });
    }

    void Output(object sender, DataReceivedEventArgs e)
    {
        if (e.Data == null) return;
        if (e.Data.StartsWith("STEP ")) Status(e.Data.Substring(5));
        else if (e.Data.StartsWith("DETAIL ")) {
            Log(e.Data);
            Activity(e.Data.Substring(7));
        }
        else if (e.Data.StartsWith("COUNT ")) {
            var parts = e.Data.Split(' ');
            int current, total;
            if (parts.Length == 4 && Int32.TryParse(parts[1], out current) && Int32.TryParse(parts[2], out total))
                PackageCount(current, total, "Checking " + parts[3]);
        }
        else if (e.Data.StartsWith("BYTES ")) {
            var parts = e.Data.Split(' ');
            long loaded, size, speed;
            if (parts.Length == 4 && Int64.TryParse(parts[1], out loaded) && Int64.TryParse(parts[2], out size)
                && Int64.TryParse(parts[3], out speed)) Bytes(loaded, size, speed);
        } else {
            string line = e.Data.Trim();
            if (line.StartsWith("Downloading ") || line.StartsWith("Downloaded ")) {
                // uv reports the larger transfers, not a byte stream or every
                // package. Keep showing what's pending when a small one finishes.
                lock (downloads) {
                    if (line.StartsWith("Downloading ")) downloads.Add(line.Substring(12));
                    else {
                        string name = line.Substring(11).Split(' ')[0];
                        finishedDownloads += downloads.RemoveAll(item => item.Split(' ')[0] == name);
                    }
                    if (downloads.Count == 0) Activity("Preparing downloaded files…");
                    else Activity("Downloading " + downloads[0] + (downloads.Count > 1 ? "  +" + (downloads.Count - 1) : "") +
                        (finishedDownloads > 0 ? "   ·   " + finishedDownloads + " done" : ""));
                }
            }
            else if (line.StartsWith("Prepared"))
                Activity("Unpacking packages. This can take a few minutes.");
            else if (line.StartsWith("Installed") || line.StartsWith("Building"))
                Activity(line);
            Log(e.Data);
        }
    }

    void Run(string tool, string arguments, int packages = 0, string localCache = null)
    {
        var start = new ProcessStartInfo(tool, arguments) {
            WorkingDirectory = program, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
        };
        var env = start.EnvironmentVariables;
        foreach (string key in env.Keys.Cast<string>().ToArray())
            if (key.StartsWith("UV_") || key.StartsWith("PIP_") || key == "PYTHONPATH" || key == "PYTHONHOME" || key == "VIRTUAL_ENV") env.Remove(key);
        env["UV_PYTHON_INSTALL_DIR"] = Path.Combine(runtime, "python");
        env["UV_HTTP_TIMEOUT"] = "180";
        env["UV_CACHE_DIR"] = localCache ?? Path.Combine(cache, "packages");
        env["UV_LINK_MODE"] = localCache == null ? "hardlink" : "copy";
        env["VELVI_SETUP_DIR"] = AppDomain.CurrentDomain.BaseDirectory;
        env["VELVI_SETUP_OFFLINE"] = offlineTest ? "1" : "0";
        if (offlineTest) {
            env["UV_OFFLINE"] = "1";
            env["HF_HUB_OFFLINE"] = "1";
        }
        env["UV_CONCURRENT_DOWNLOADS"] = "4";
        env["UV_NO_PROGRESS"] = "1";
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
            if (packages > 0) {
                string site = Path.Combine(runtime, @"env\Lib\site-packages");
                int last = 0;
                while (!p.WaitForExit(500)) {
                    if (!Directory.Exists(site)) continue;
                    int present = Directory.GetDirectories(site, "*.dist-info").Length;
                    if (present > last) {
                        last = present;
                        PackageCount(present, packages, "Reader packages in place");
                    }
                }
            }
            p.WaitForExit();
            if (p.ExitCode != 0) throw new Exception(Path.GetFileName(tool) + " failed with exit code " + p.ExitCode);
        }
    }

    void GetUv(string destination)
    {
        Directory.CreateDirectory(cache);
        string path = Path.Combine(cache, UvHash + ".zip");
        if (File.Exists(path)) {
            using (var file = File.OpenRead(path)) {
                if (Digest(file) == UvHash) {
                    Activity("Reusing verified setup tools");
                    file.Position = 0;
                    using (var archive = new ZipArchive(file))
                        archive.GetEntry("uv.exe").ExtractToFile(destination, true);
                    return;
                }
            }
            File.Delete(path);
        }
        if (offlineTest) throw new IOException("No offline setup tools available.");
        ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
        Activity("Downloading setup tools…");
        string partial = path + ".part";
        long offset = File.Exists(partial) ? new FileInfo(partial).Length : 0;
        var request = (HttpWebRequest)WebRequest.Create(UvUrl);
        request.UserAgent = "VelviSetup/" + VersionName;
        if (offset > 0) request.AddRange(offset);
        HttpWebResponse response;
        try { response = (HttpWebResponse)request.GetResponse(); }
        catch (WebException ex) {
            using (var error = ex.Response as HttpWebResponse)
                if (error != null && (int)error.StatusCode == 416) File.Delete(partial);
            throw;
        }
        using (response)
        using (var source = response.GetResponseStream()) {
            if (response.StatusCode == HttpStatusCode.OK) offset = 0;
            else if (response.StatusCode != HttpStatusCode.PartialContent ||
                !(response.Headers["Content-Range"] ?? "").StartsWith("bytes " + offset + "-")) {
                File.Delete(partial);
                throw new InvalidDataException("Unexpected setup download range.");
            }
            using (var output = File.Open(partial, offset == 0 ? FileMode.Create : FileMode.Append, FileAccess.Write)) {
                long total = response.ContentLength < 0 ? 0 : offset + response.ContentLength;
                var clock = Stopwatch.StartNew();
                long last = 0;
                var buffer = new byte[65536];
                int n;
                while ((n = source.Read(buffer, 0, buffer.Length)) > 0) {
                    output.Write(buffer, 0, n);
                    if (clock.ElapsedMilliseconds - last > 125 || output.Length == total) {
                        last = clock.ElapsedMilliseconds;
                        Bytes(output.Length, total, (output.Length - offset) * 1000 / Math.Max(1, last));
                    }
                }
                if (output.Length < total) throw new EndOfStreamException();
            }
        }
        string digest;
        using (var file = File.OpenRead(partial)) digest = Digest(file);
        if (digest != UvHash) {
            File.Delete(partial);
            throw new InvalidDataException("Package manager checksum mismatch.");
        }
        File.Move(partial, path);
        using (var archive = ZipFile.OpenRead(path))
            archive.GetEntry("uv.exe").ExtractToFile(destination, true);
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

    string LockText(string folder)
    {
        return File.ReadAllText(Path.Combine(folder, "windows.lock")).Replace("\r\n", "\n");
    }

    string RuntimeBase()
    {
        using (var bytes = new MemoryStream(Encoding.UTF8.GetBytes(LockText(program))))
            return Path.Combine(root, "runtimes", "31213-" + Digest(bytes).Substring(0, 16));
    }

    bool Reuse(string candidate)
    {
        runtime = candidate;
        try {
            CheckFolder(runtime);
            if (!File.Exists(python) || !File.Exists(pythonw) ||
                !File.Exists(Path.Combine(runtime, "windows.lock")) || LockText(runtime) != LockText(program))
                return false;
            Activity("Checking the existing private Python environment…");
            Run(python, "-I -B -X utf8 check_runtime.py " + Quote(runtime));
            Log("Reusing runtime " + runtime);
            return true;
        }
        catch (Exception ex) {
            Log("Skipping incompatible runtime " + runtime + ": " + ex.Message);
            return false;
        }
    }

    bool LocalTools(string uv)
    {
        string archive = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "Velvi.local.zip");
        if (!File.Exists(archive)) return false;
        using (var pin = Assembly.GetExecutingAssembly().GetManifestResourceStream("tools.sha256")) {
            if (pin == null) return false;
            Activity("Checking local Python and setup tools…");
            using (var file = File.OpenRead(archive))
            using (var reader = new StreamReader(pin)) {
                if (Digest(file) != reader.ReadToEnd().Trim()) {
                    Log("Ignoring local tools with a different checksum.");
                    return false;
                }
                file.Position = 0;
                using (var zip = new ZipArchive(file)) {
                    zip.GetEntry("uv.exe").ExtractToFile(uv, true);
                    string folder = Path.Combine(runtime, "python");
                    if (!Directory.Exists(folder)) {
                        // Keep temporary paths short for .NET Framework's MAX_PATH limit.
                        string staging = Path.Combine(root, Path.GetRandomFileName());
                        if (Directory.Exists(staging)) throw new IOException("Staging folder already exists.");
                        Directory.CreateDirectory(staging);
                        try {
                            foreach (var entry in zip.Entries.Where(e => e.FullName.StartsWith("python/"))) {
                                string path = Path.GetFullPath(Path.Combine(staging, entry.FullName.Substring(7)));
                                if (!path.StartsWith(staging + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                                    throw new InvalidDataException("Unexpected local Python file.");
                                Directory.CreateDirectory(Path.GetDirectoryName(path));
                                entry.ExtractToFile(path);
                            }
                            Directory.Move(staging, folder);
                        }
                        finally {
                            if (Directory.Exists(staging)) {
                                CheckFolder(staging);
                                Directory.Delete(staging, true);
                            }
                        }
                    }
                }
            }
        }
        Log("Reusing verified local setup tools.");
        return true;
    }

    void InstallPackages(string uv, int packages)
    {
        string command = "--no-config pip install --python " + Quote(python) + " --no-deps --require-hashes -r windows.lock";
        string shared = Environment.GetEnvironmentVariable("UV_CACHE_DIR");
        if (String.IsNullOrEmpty(shared))
            shared = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "uv", "cache");
        if (Path.IsPathRooted(shared) && Directory.Exists(shared)) {
            Activity("Checking local packages against Velvi’s required versions…");
            try {
                // Copy into the new private environment, never modify the development venv.
                Run(uv, "--offline " + command, packages, shared);
                Log("Installed reader packages from the local uv cache offline.");
                return;
            }
            catch (Exception ex) {
                Log("Local cache incomplete. Trying the private cache. " + ex.Message);
                Activity("Checking remaining packages…");
            }
        }
        Run(uv, command, packages);
    }

    void PrepareRuntime()
    {
        Status("Checking for installed packages");
        // A venv contains absolute paths. Reuse it in place, never move it or
        // run a package installer against a previously activated environment.
        string prefix = RuntimeBase();
        string parent = Path.GetDirectoryName(prefix);
        CheckFolder(parent);
        var candidates = Directory.Exists(parent) ? Directory.GetDirectories(parent, Path.GetFileName(prefix) + "-*") : new string[0];
        if (candidates.Where(path => IsSlot(path, prefix)).Any(Reuse) ||
            Reuse(Path.Combine(root, "program", "1.4.0")) || Reuse(Path.Combine(root, "program", "1.3.0"))) {
            Status("Reusing verified reader packages", 4);
            return;
        }

        if (cacheTest) throw new IOException("No compatible cached runtime.");
        // Only a slot explicitly marked as unfinished can be written again.
        // A missing or damaged lock on a live runtime must never make it writable.
        string pending;
        for (int slot = 0; ; slot++) {
            runtime = prefix + "-" + slot;
            CheckFolder(runtime);
            pending = Path.Combine(runtime, "windows.lock.pending");
            if (!Directory.Exists(runtime)) {
                Directory.CreateDirectory(runtime);
                File.Copy(Path.Combine(program, "windows.lock"), pending);
                break;
            }
            if (File.Exists(pending) && !File.Exists(Path.Combine(runtime, "windows.lock")) &&
                File.ReadAllText(pending).Replace("\r\n", "\n") == LockText(program)) break;
        }
        CheckFolder(cache);
        Status("Preparing setup tools", 2);
        Directory.CreateDirectory(cache);
        string uv = Path.Combine(cache, "uv.exe");
        bool local = LocalTools(uv);
        for (int attempt = 1; !local; attempt++) {
            try { GetUv(uv); break; }
            catch (Exception ex) {
                if (!(ex is IOException || ex is WebException || ex is InvalidDataException)) throw;
                Log(ex.ToString());
                if (offlineTest || attempt == 3) throw new IOException("Could not download verified setup tools.", ex);
                Activity("Download interrupted. Retrying (" + (attempt + 1) + " of 3)…");
                Thread.Sleep(attempt * 2000);
            }
        }
        try {
            Status("Preparing Python 3.12");
            Run(uv, "--no-config venv --managed-python --python 3.12.13 --allow-existing " + Quote(Path.Combine(runtime, "env")));
            downloads.Clear();
            finishedDownloads = 0;
            int packages = LockText(program).Split('\n').Count(s => s.Length > 0 && !Char.IsWhiteSpace(s[0]) && s[0] != '#');
            Status("Installing " + packages + " reader packages");
            InstallPackages(uv, packages);
            Status("Checking installed packages", 4);
            try {
                Run(uv, "--no-config pip check --python " + Quote(python));
                Run(python, "-I -B -X utf8 check_runtime.py " + Quote(runtime));
            }
            catch {
                // Recreate a broken environment from the cache on the next try.
                File.Delete(pending);
                throw;
            }
            File.Move(pending, Path.Combine(runtime, "windows.lock"));
        }
        finally { File.Delete(uv); }
    }

    void Install()
    {
        CheckFolder(program);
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
                if (File.Exists(path)) {
                    using (var old = File.OpenRead(path))
                    using (var source = entry.Open())
                        if (Digest(old) == Digest(source)) continue;
                }
                entry.ExtractToFile(path, true);
            }
        }
        PrepareRuntime();
        if (cacheTest) {
            Run(python, "-E -s -B -X utf8 -c \"from prepare import prepare_models; prepare_models(offline=True)\"");
            Log("Offline cache check complete.");
            return;
        }
        Run(python, "-E -s -X utf8 -u prepare.py");
        if (!test && Running()) throw new Exception("Quit Velvi from the tray before installing.");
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
                key.SetValue("VelviRuntime", runtime);
                key.SetValue("UninstallString", Quote(setupFile) + " --uninstall");
                key.SetValue("NoModify", 1);
                key.SetValue("NoRepair", 1);
            }
            Process.Start(new ProcessStartInfo(pythonw, Quote(launcher)) { WorkingDirectory = program, UseShellExecute = false });
        }
        Log("Installation complete.");
    }

    void CheckFolder(string folder)
    {
        for (var dir = new DirectoryInfo(folder); dir != null; dir = dir.Parent) {
            if (dir.Exists && dir.Attributes.HasFlag(FileAttributes.ReparsePoint))
                throw new IOException("Unexpected redirected folder. No files removed.");
            if (dir.FullName.Equals(root, StringComparison.OrdinalIgnoreCase)) return;
        }
        throw new IOException("Unexpected installation folder. No files removed.");
    }

    static bool IsSlot(string path, string prefix)
    {
        int slot;
        return path.StartsWith(prefix + "-", StringComparison.OrdinalIgnoreCase) &&
            Int32.TryParse(path.Substring(prefix.Length + 1), out slot) && slot >= 0 && path == prefix + "-" + slot;
    }

    int Uninstall()
    {
        if (Running()) { MessageBox.Show("Quit Velvi from the tray first."); return 1; }
        using (var key = Registry.CurrentUser.OpenSubKey(Key)) {
            if (key == null || !program.Equals(key.GetValue("InstallLocation") as string, StringComparison.OrdinalIgnoreCase))
                throw new IOException("Use the installed version of Velvi Setup.");
            runtime = key.GetValue("VelviRuntime") as string;
        }
        CheckFolder(program);
        CheckFolder(cache);
        if (runtime == null || !(runtime == Path.Combine(root, "program", "1.4.0") ||
            runtime == Path.Combine(root, "program", "1.3.0") ||
            IsSlot(runtime, RuntimeBase())))
            throw new IOException("Unexpected runtime location. No files removed.");
        CheckFolder(runtime);
        if (!File.Exists(launcher) || LockText(runtime) != LockText(program))
            throw new IOException("Unexpected installation files. No files removed.");
        if (MessageBox.Show("Uninstall Velvi? Your settings, voices and cached models will be kept.",
            "Velvi", MessageBoxButtons.YesNo) != DialogResult.Yes) return 1;
        using (var key = Registry.CurrentUser.OpenSubKey(RunKey, true))
            if (key != null && String.Equals(key.GetValue("Velvi") as string, Quote(pythonw) + " " + Quote(launcher),
                StringComparison.OrdinalIgnoreCase)) key.DeleteValue("Velvi", false);
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        foreach (var path in new[] {desktop, menu})
            if (File.Exists(path) && String.Equals((string)shell.CreateShortcut(path).TargetPath, pythonw,
                StringComparison.OrdinalIgnoreCase)) File.Delete(path);
        Directory.Delete(runtime, true);
        if (Directory.Exists(cache)) Directory.Delete(cache, true);
        Directory.Delete(program, true);
        Registry.CurrentUser.DeleteSubKey(Key, false);
        MessageBox.Show("Velvi was removed. The setup file and your data remain in " + root);
        return 0;
    }
}
