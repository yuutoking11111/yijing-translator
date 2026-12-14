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
        string scripts = Path.Combine(baseDir, ".venv", "Scripts");
        string python = Path.Combine(scripts, "pythonw.exe");
        if (!File.Exists(python))
        {
            python = Path.Combine(scripts, "python.exe");
            if (!File.Exists(python))
                return ShowError("找不到 .venv\\Scripts\\pythonw.exe 或 python.exe。\n请先在译境目录中准备好 .venv 环境，再重新启动。");
        }

        var arguments = new StringBuilder("-m local_llm_translator gui");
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
            string previous = start.EnvironmentVariables["PYTHONPATH"];
            start.EnvironmentVariables["PYTHONPATH"] = Path.Combine(baseDir, "src")
                + (String.IsNullOrEmpty(previous) ? "" : Path.PathSeparator + previous);

            using (Process child = Process.Start(start))
            {
                if (child == null)
                    return ShowError("无法启动译境。请检查 .venv 环境，或使用目录中的启动脚本查看错误。");
            }
        }
        catch (Win32Exception error)
        {
            return ShowError("无法启动译境。请检查 .venv 环境，或使用目录中的启动脚本查看错误。\n\n" + error.Message);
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
