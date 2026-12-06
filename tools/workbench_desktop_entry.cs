// Windows 程序入口。工作台启动和窗口管理由 Python 负责。
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("GA 工作台")]
[assembly: AssemblyProduct("GA 工作台")]
[assembly: AssemblyVersion("1.0.0.0")]

internal static class Entry
{
    [STAThread]
    private static int Main()
    {
        try
        {
            string root = AppDomain.CurrentDomain.BaseDirectory;
            string python = Path.Combine(root, @".venv\Scripts\pythonw.exe");
            string script = Path.Combine(root, @"tools\workbench_desktop.py");
            if (!File.Exists(python) || !File.Exists(script))
                throw new IOException("启动环境缺失，请运行 安装GA工作台应用.cmd。");

            var info = new ProcessStartInfo(python, "-B -X utf8 \"" + script + "\"")
            {
                WorkingDirectory = root,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            using (Process.Start(info)) { }
            return 0;
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, "GA 工作台启动失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
