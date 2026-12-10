using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.NetworkInformation;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("卫戍协议 · 对局看板")]
[assembly: AssemblyProduct("Arknights Stronghold Protocol Toolkit")]

internal static class Dashboard
{
    internal const string Url = "http://127.0.0.1:8765/";

    private static bool IsReady()
    {
        var listeners = IPGlobalProperties.GetIPGlobalProperties().GetActiveTcpListeners();
        if (!Array.Exists(listeners, endpoint => endpoint.Port == 8765 &&
                          (endpoint.Address.Equals(IPAddress.Loopback) || endpoint.Address.Equals(IPAddress.Any))))
            return false;

        var request = (HttpWebRequest)WebRequest.Create(Url);
        request.Proxy = null;
        request.AllowAutoRedirect = false;
        request.Timeout = 3000;
        request.ReadWriteTimeout = 3000;
        try
        {
            using (var response = (HttpWebResponse)request.GetResponse())
            using (var reader = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
            {
                var head = new char[1024];
                int count = reader.ReadBlock(head, 0, head.Length);
                if (response.StatusCode == HttpStatusCode.OK &&
                    new string(head, 0, count).Contains("<title>卫戍协议 · 对局观测</title>"))
                    return true;
            }
        }
        catch (WebException ex)
        {
            if (ex.Status == WebExceptionStatus.ConnectFailure)
                return false;
            if (ex.Response != null)
                ex.Response.Dispose();
        }
        throw new InvalidOperationException("本机端口 8765 已占用或无响应。请检查正在使用该端口的程序。");
    }

    internal static void EnsureRunning(string root)
    {
        if (IsReady())
            return;
        string python = Path.Combine(root, @".venv\Scripts\python.exe");
        if (!File.Exists(python) || !File.Exists(Path.Combine(root, "dashboard.py")) ||
            !File.Exists(Path.Combine(root, "dashboard.html")))
            throw new FileNotFoundException("找不到看板文件或 Python 环境。请将启动器保留在工具包根目录，并按 README.md 配置环境。");

        var start = new ProcessStartInfo(python, "-E -s -X utf8 dashboard.py --port 8765")
        {
            WorkingDirectory = root,
            UseShellExecute = false,
            CreateNoWindow = true
        };
        using (var process = Process.Start(start))
        {
            var elapsed = Stopwatch.StartNew();
            while (elapsed.Elapsed < TimeSpan.FromSeconds(30))
            {
                if (IsReady())
                    return;
                if (process.HasExited)
                    throw new InvalidOperationException("看板服务已退出。请在工具包目录运行以下命令查看原因。\n\n.\\.venv\\Scripts\\python.exe -X utf8 dashboard.py");
                Thread.Sleep(180);
            }
        }
        throw new TimeoutException("等待看板启动超时。请稍后重新双击启动器。");
    }

    [STAThread]
    private static void Main()
    {
        try
        {
            bool first;
            using (var instance = new Mutex(true, @"Local\StrongholdProtocolDashboardLauncher", out first))
            {
                if (!first)
                    return;
                EnsureRunning(AppDomain.CurrentDomain.BaseDirectory);
                Process.Start(new ProcessStartInfo(Url) { UseShellExecute = true });
            }
        }
        catch (Exception ex)
        {
            MessageBox.Show(ex.Message + "\n\n看板地址  " + Url, "卫戍协议 · 对局看板",
                            MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
