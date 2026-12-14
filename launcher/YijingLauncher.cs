// SPDX-License-Identifier: MIT
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("译境")]
[assembly: AssemblyProduct("译境")]
[assembly: AssemblyDescription("本地大模型游戏汉化工作台")]
[assembly: AssemblyVersion("2.0.0.0")]

internal static class YijingLauncher
{
    [STAThread]
    private static int Main(string[] args)
    {
        string baseDir = AppDomain.CurrentDomain.BaseDirectory;
        string runtimeDir = Path.Combine(baseDir, "runtime");
        string venvScripts = Path.Combine(baseDir, ".venv", "Scripts");
        string[] candidates = new[]
        {
            Path.Combine(runtimeDir, "pythonw.exe"),
            Path.Combine(runtimeDir, "python.exe"),
            Path.Combine(venvScripts, "pythonw.exe"),
            Path.Combine(venvScripts, "python.exe")
        };

        string python = null;
        bool isPortableRuntime = false;
        for (int i = 0; i < candidates.Length; i++)
        {
            if (File.Exists(candidates[i]))
            {
                python = candidates[i];
                isPortableRuntime = i < 2;
                break;
            }
        }
        if (python == null)
            return ShowError("找不到内置运行环境 (runtime) 或开发环境 (.venv)。\n请完整解压绿色整合包，或在源码目录准备好 .venv 后重新启动。");

        var arguments = new StringBuilder(isPortableRuntime ? "-s -m local_llm_translator gui" : "-m local_llm_translator gui");
        foreach (string arg in args)
            arguments.Append(' ').Append(QuoteArgument(arg));

        try
        {
            var start = new ProcessStartInfo(python, arguments.ToString())
            {
                WorkingDirectory = baseDir,
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden
            };
            start.EnvironmentVariables.Remove("PYTHONHOME");
            if (isPortableRuntime)
            {
                start.EnvironmentVariables.Remove("PYTHONPATH");
                start.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
            }
            else
            {
                string previous = start.EnvironmentVariables["PYTHONPATH"];
                start.EnvironmentVariables["PYTHONPATH"] = Path.Combine(baseDir, "src")
                    + (String.IsNullOrEmpty(previous) ? "" : Path.PathSeparator + previous);
            }

            using (Process child = Process.Start(start))
            {
                if (child == null)
                    return ShowError("无法启动译境。请检查运行环境，或双击「译境-调试启动.bat」查看错误信息。");
            }
        }
        catch (Win32Exception error)
        {
            return ShowError("无法启动译境。请检查运行环境，或双击「译境-调试启动.bat」查看错误信息。\n\n" + error.Message);
        }
        return 0;
    }

    private static int ShowError(string message)
    {
        MessageBox.Show(message, "译境", MessageBoxButtons.OK, MessageBoxIcon.Error);
        return 1;
    }

    private static string QuoteArgument(string argument)
    {
        // Windows doubles backslashes before a literal quote or the closing quote.
        var quoted = new StringBuilder().Append('"');
        int backslashes = 0;
        foreach (char character in argument)
        {
            if (character == '\\')
            {
                backslashes++;
                continue;
            }
            quoted.Append('\\', character == '"' ? backslashes * 2 + 1 : backslashes);
            quoted.Append(character);
            backslashes = 0;
        }
        return quoted.Append('\\', backslashes * 2).Append('"').ToString();
    }
}
