// Single-file launcher for mail-agent-cli.exe (built by dev/build_exe.py; C# 5 for the
// .NET Framework 4.x csc that ships with Windows).
//
// The PyInstaller one-folder build is embedded as the "payload.zip" resource. The first
// run of a given build unpacks it into a per-user cache
//     %USERPROFILE%\AppData\Local\mail-agent-cli\runtime\<payload id>\
// and every run starts the cached mail-agent-cli.exe with the same arguments, working
// directory, environment and standard handles, then exits with its exit code. This
// replaces PyInstaller --onefile, which unpacked about 27 MB to a new temp folder on
// every call.
//
// Unpacking goes to a unique ".tmp-*" sibling that is renamed into place only after a
// ".complete" marker is written, so a half-written folder is never used; a named mutex
// keeps parallel first runs from all unpacking the same build. The child is not put in a
// job object, so the settings page it may spawn (detached) outlives this process.
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

internal static class Launcher
{
    private const string AppExe = "mail-agent-cli.exe";
    private const string Marker = ".complete";
    private const string PayloadResource = "payload.zip";
    private const string TempPrefix = ".tmp-";
    private const string DiscardPrefix = ".del-";
    // Longer than any normal unpack, well inside QwenWork's 120 s per call.
    private const int LockWaitMilliseconds = 60000;
    private static readonly TimeSpan StaleTempAge = TimeSpan.FromHours(1);

    private static int Main()
    {
        try
        {
            return Run();
        }
        catch (Exception ex)
        {
            Fail(ex.Message);
            return 1;
        }
    }

    private static int Run()
    {
        // Ctrl+C reaches the child through the shared console; this process just waits.
        SetConsoleCtrlHandler(IgnoreCtrl, true);
        string arguments = ArgumentTail(Environment.CommandLine);
        string lastError = "找不到可写的缓存目录";
        foreach (string root in CacheRoots())
        {
            string runtimeRoot = Path.Combine(Path.Combine(root, "mail-agent-cli"), "runtime");
            for (int attempt = 0; attempt < 2; attempt++)
            {
                string directory;
                bool unpacked;
                try
                {
                    directory = EnsureRuntime(runtimeRoot, out unpacked);
                }
                catch (Exception ex)
                {
                    lastError = ex.Message;
                    break; // next cache root
                }
                IntPtr process;
                int error = StartChild(Path.Combine(directory, AppExe), arguments, out process);
                if (error == 0)
                {
                    if (unpacked)
                    {
                        // Old builds and leftovers; runs while the child works.
                        CleanUp(runtimeRoot, directory);
                    }
                    return WaitForChild(process);
                }
                lastError = new Win32Exception(error).Message;
                // E.g. the cached exe was removed or quarantined: unpack a fresh copy once.
                Discard(runtimeRoot, directory);
            }
        }
        Fail(lastError);
        return 1;
    }

    // ------------------------------------------------------------------ cache

    // Lazy, so a warm run only looks at the first. QwenWork passes USERPROFILE and TEMP
    // but not LOCALAPPDATA; the shell's LocalAppData is usually the same folder.
    private static IEnumerable<string> CacheRoots()
    {
        Func<string>[] sources =
        {
            () => Path.Combine(Path.Combine(Environment.GetEnvironmentVariable("USERPROFILE"), "AppData"), "Local"),
            () => Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            Path.GetTempPath,
        };
        List<string> seen = new List<string>();
        foreach (Func<string> source in sources)
        {
            string root = FullPathOrNull(source);
            if (root == null || seen.Exists(delegate(string other) { return string.Equals(other, root, StringComparison.OrdinalIgnoreCase); }))
            {
                continue;
            }
            seen.Add(root);
            yield return root;
        }
    }

    private static string FullPathOrNull(Func<string> source)
    {
        try
        {
            string path = source();
            return string.IsNullOrEmpty(path) ? null : Path.GetFullPath(path).TrimEnd(Path.DirectorySeparatorChar);
        }
        catch (Exception)
        {
            return null;
        }
    }

    private static bool IsComplete(string directory)
    {
        if (!File.Exists(Path.Combine(directory, Marker)) || !File.Exists(Path.Combine(directory, AppExe)))
        {
            return false;
        }
        // Files may go missing later (a cleanup tool, a scanner, a person): then unpack
        // again rather than start a broken app. Counting takes about 20 ms.
        int files = 0;
        try
        {
            foreach (string file in Directory.EnumerateFiles(directory, "*", SearchOption.AllDirectories))
            {
                files++;
            }
        }
        catch (Exception)
        {
            return false;
        }
        return files >= BuildInfo.FileCount + 1; // the payload plus the marker
    }

    private static string EnsureRuntime(string runtimeRoot, out bool unpacked)
    {
        unpacked = false;
        string directory = Path.Combine(runtimeRoot, BuildInfo.PayloadId);
        if (IsComplete(directory))
        {
            return directory;
        }
        Directory.CreateDirectory(runtimeRoot);
        // Only saves work: without the lock (timeout, error) the rename still keeps it right.
        Mutex mutex = null;
        bool owned = false;
        try
        {
            mutex = new Mutex(false, @"Local\mail-agent-cli-runtime-" + BuildInfo.PayloadId);
            owned = mutex.WaitOne(LockWaitMilliseconds);
        }
        catch (AbandonedMutexException)
        {
            owned = true; // the previous holder died; its staging folder is never used
        }
        catch (Exception)
        {
        }
        try
        {
            if (IsComplete(directory))
            {
                return directory;
            }
            unpacked = true;
            return Unpack(runtimeRoot, directory);
        }
        finally
        {
            if (owned)
            {
                mutex.ReleaseMutex();
            }
            if (mutex != null)
            {
                mutex.Dispose();
            }
        }
    }

    [MethodImpl(MethodImplOptions.NoInlining)] // keeps System.IO.Compression off the warm path
    private static string Unpack(string runtimeRoot, string directory)
    {
        string staging = Path.Combine(runtimeRoot, TempPrefix + Guid.NewGuid().ToString("N"));
        try
        {
            string stagingFull = Path.GetFullPath(staging) + Path.DirectorySeparatorChar;
            Directory.CreateDirectory(staging);
            using (Stream payload = Assembly.GetExecutingAssembly().GetManifestResourceStream(PayloadResource))
            {
                if (payload == null)
                {
                    throw new InvalidOperationException("程序内缺少运行文件（payload.zip）");
                }
                using (ZipArchive archive = new ZipArchive(payload, ZipArchiveMode.Read))
                {
                    byte[] buffer = new byte[1 << 16];
                    foreach (ZipArchiveEntry entry in archive.Entries)
                    {
                        string target = Path.GetFullPath(Path.Combine(staging, entry.FullName.Replace('/', '\\')));
                        if (!target.StartsWith(stagingFull, StringComparison.OrdinalIgnoreCase))
                        {
                            throw new InvalidDataException("payload.zip 里有越界路径：" + entry.FullName);
                        }
                        if (entry.FullName.EndsWith("/"))
                        {
                            Directory.CreateDirectory(target);
                            continue;
                        }
                        Directory.CreateDirectory(Path.GetDirectoryName(target));
                        using (Stream input = entry.Open())
                        using (FileStream output = new FileStream(target, FileMode.CreateNew, FileAccess.Write, FileShare.None, 1 << 16))
                        {
                            int read;
                            while ((read = input.Read(buffer, 0, buffer.Length)) > 0)
                            {
                                output.Write(buffer, 0, read);
                            }
                        }
                    }
                }
            }
            File.WriteAllText(Path.Combine(staging, Marker), BuildInfo.PayloadId);
            return Publish(runtimeRoot, staging, directory);
        }
        catch (Exception)
        {
            RemoveTree(staging);
            throw;
        }
    }

    private static string Publish(string runtimeRoot, string staging, string directory)
    {
        for (int attempt = 0; ; attempt++)
        {
            try
            {
                Directory.Move(staging, directory);
                return directory;
            }
            catch (Exception ex)
            {
                if (!(ex is IOException) && !(ex is UnauthorizedAccessException))
                {
                    throw;
                }
            }
            if (IsComplete(directory))
            {
                // Another process (e.g. in another session) got there first.
                RemoveTree(staging);
                return directory;
            }
            if (Directory.Exists(directory))
            {
                Discard(runtimeRoot, directory); // incomplete leftover
            }
            if (attempt >= 20)
            {
                // Still blocked (e.g. a scanner holds a new file): run from the staging
                // copy, which is complete. CleanUp removes it once it is old and unused.
                return staging;
            }
            Thread.Sleep(100);
        }
    }

    private static void Discard(string runtimeRoot, string directory)
    {
        TryRemoveUnused(directory, Path.Combine(runtimeRoot, DiscardPrefix + Guid.NewGuid().ToString("N")));
    }

    private static void CleanUp(string runtimeRoot, string current)
    {
        try
        {
            foreach (string directory in Directory.GetDirectories(runtimeRoot))
            {
                if (string.Equals(directory, current, StringComparison.OrdinalIgnoreCase))
                {
                    continue;
                }
                string name = Path.GetFileName(directory);
                if (name.StartsWith(TempPrefix, StringComparison.Ordinal)
                    && DateTime.UtcNow - Directory.GetCreationTimeUtc(directory) < StaleTempAge)
                {
                    continue; // possibly another process still unpacking
                }
                TryRemoveUnused(directory, null);
            }
        }
        catch (Exception)
        {
        }
    }

    // Deletes a runtime folder unless a process is running from it: a running exe can't
    // be opened for writing, and while we hold it nobody can start it. With `aside`, the
    // folder is renamed there first so its name is free even if some file stays locked.
    // (Renaming alone is no test: Windows renames a folder whose exe is running.)
    private static void TryRemoveUnused(string directory, string aside)
    {
        string exe = Path.Combine(directory, AppExe);
        FileStream hold;
        try
        {
            hold = File.Exists(exe)
                ? new FileStream(exe, FileMode.Open, FileAccess.ReadWrite, FileShare.Delete, 1, FileOptions.DeleteOnClose)
                : null;
        }
        catch (Exception)
        {
            return; // in use: leave it
        }
        try
        {
            File.Delete(Path.Combine(directory, Marker));
            if (aside != null)
            {
                Directory.Move(directory, aside);
                directory = aside;
            }
        }
        catch (Exception)
        {
        }
        finally
        {
            if (hold != null)
            {
                hold.Dispose(); // deletes the exe
            }
        }
        RemoveTree(directory);
    }

    private static void RemoveTree(string directory)
    {
        try
        {
            Directory.Delete(directory, true);
        }
        catch (Exception)
        {
        }
    }

    // ------------------------------------------------------------------ child

    // The command line after argv[0], verbatim (CRT rule: quotes toggle, no escapes),
    // so the child parses exactly the arguments this process was given.
    private static string ArgumentTail(string commandLine)
    {
        bool quoted = false;
        int index = 0;
        for (; index < commandLine.Length; index++)
        {
            char c = commandLine[index];
            if (c == '"')
            {
                quoted = !quoted;
            }
            else if (!quoted && (c == ' ' || c == '\t'))
            {
                break;
            }
        }
        return commandLine.Substring(index);
    }

    private static int StartChild(string exe, string arguments, out IntPtr process)
    {
        process = IntPtr.Zero;
        StartupInfo startup = new StartupInfo();
        startup.cb = Marshal.SizeOf(typeof(StartupInfo));
        startup.dwFlags = StartfUseStdHandles;
        startup.hStdInput = InheritableStdHandle(StdInputHandle);
        startup.hStdOutput = InheritableStdHandle(StdOutputHandle);
        startup.hStdError = InheritableStdHandle(StdErrorHandle);
        // Share our console; with none at all, don't let the child pop one up.
        uint flags = GetConsoleCP() == 0 ? CreateNoWindow : 0u;
        StringBuilder commandLine = new StringBuilder("\"" + exe + "\"" + arguments);
        ProcessInformation info;
        if (!CreateProcessW(exe, commandLine, IntPtr.Zero, IntPtr.Zero, true, flags, IntPtr.Zero, null, ref startup, out info))
        {
            return Marshal.GetLastWin32Error();
        }
        CloseHandle(info.hThread);
        process = info.hProcess;
        return 0;
    }

    private static IntPtr InheritableStdHandle(int which)
    {
        IntPtr handle = GetStdHandle(which);
        if (handle != IntPtr.Zero && handle != InvalidHandleValue)
        {
            SetHandleInformation(handle, HandleFlagInherit, HandleFlagInherit);
        }
        return handle;
    }

    private static int WaitForChild(IntPtr process)
    {
        WaitForSingleObject(process, Infinite);
        uint code;
        if (!GetExitCodeProcess(process, out code))
        {
            code = 1;
        }
        CloseHandle(process);
        return unchecked((int)code);
    }

    // ------------------------------------------------------------------ errors

    // Same shape as the app's own failures: one UTF-8 JSON line on stdout.
    private static void Fail(string detail)
    {
        string message = "邮箱助手启动失败：" + (detail ?? "").Trim().TrimEnd('。', '.') + "。请联系 IT。";
        string line = "{\"ok\":false,\"error\":\"" + JsonEscape(message) + "\"}\n";
        try
        {
            byte[] bytes = new UTF8Encoding(false).GetBytes(line);
            using (Stream stdout = Console.OpenStandardOutput())
            {
                stdout.Write(bytes, 0, bytes.Length);
                stdout.Flush();
            }
        }
        catch (Exception)
        {
        }
    }

    private static string JsonEscape(string text)
    {
        StringBuilder builder = new StringBuilder(text.Length + 16);
        foreach (char c in text)
        {
            if (c == '"' || c == '\\')
            {
                builder.Append('\\').Append(c);
            }
            else if (c < 0x20)
            {
                builder.Append("\\u").Append(((int)c).ToString("x4"));
            }
            else
            {
                builder.Append(c);
            }
        }
        return builder.ToString();
    }

    // ------------------------------------------------------------------ Win32

    private const int StdInputHandle = -10;
    private const int StdOutputHandle = -11;
    private const int StdErrorHandle = -12;
    private const uint HandleFlagInherit = 0x1;
    private const int StartfUseStdHandles = 0x100;
    private const uint CreateNoWindow = 0x08000000;
    private const uint Infinite = 0xFFFFFFFF;
    private static readonly IntPtr InvalidHandleValue = new IntPtr(-1);

    private delegate bool ConsoleCtrlHandler(uint ctrlType);

    // Kept in a static field so the delegate is never collected.
    private static readonly ConsoleCtrlHandler IgnoreCtrl = delegate(uint ctrlType)
    {
        return ctrlType == 0 || ctrlType == 1; // Ctrl+C, Ctrl+Break
    };

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct StartupInfo
    {
        public int cb;
        public string lpReserved;
        public string lpDesktop;
        public string lpTitle;
        public int dwX;
        public int dwY;
        public int dwXSize;
        public int dwYSize;
        public int dwXCountChars;
        public int dwYCountChars;
        public int dwFillAttribute;
        public int dwFlags;
        public short wShowWindow;
        public short cbReserved2;
        public IntPtr lpReserved2;
        public IntPtr hStdInput;
        public IntPtr hStdOutput;
        public IntPtr hStdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct ProcessInformation
    {
        public IntPtr hProcess;
        public IntPtr hThread;
        public int dwProcessId;
        public int dwThreadId;
    }

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool CreateProcessW(
        string lpApplicationName,
        StringBuilder lpCommandLine,
        IntPtr lpProcessAttributes,
        IntPtr lpThreadAttributes,
        bool bInheritHandles,
        uint dwCreationFlags,
        IntPtr lpEnvironment,
        string lpCurrentDirectory,
        ref StartupInfo lpStartupInfo,
        out ProcessInformation lpProcessInformation);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr GetStdHandle(int nStdHandle);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetHandleInformation(IntPtr hObject, uint dwMask, uint dwFlags);

    [DllImport("kernel32.dll")]
    private static extern uint GetConsoleCP();

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetConsoleCtrlHandler(ConsoleCtrlHandler handler, bool add);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint WaitForSingleObject(IntPtr hHandle, uint dwMilliseconds);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetExitCodeProcess(IntPtr hProcess, out uint lpExitCode);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr hObject);
}
