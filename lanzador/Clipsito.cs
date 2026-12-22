using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("Clipsito")]
[assembly: AssemblyProduct("Clipsito")]
[assembly: AssemblyCompany("Clipsito")]
[assembly: AssemblyDescription("Abre Clipsito en su ventana propia.")]
[assembly: AssemblyVersion("1.10.0.0")]
[assembly: AssemblyFileVersion("1.10.0.0")]

internal static class ClipsitoLauncher
{
    [STAThread]
    private static void Main()
    {
        try
        {
            string raiz = BuscarProyecto();
            if (raiz == null)
            {
                MostrarError("No se encontro la instalacion de Clipsito.\nEjecuta setup.bat y vuelve a abrir la aplicacion.");
                return;
            }

            string pythonw = Path.Combine(raiz, ".venv", "Scripts", "pythonw.exe");
            if (!File.Exists(pythonw))
                pythonw = "pythonw.exe";

            string desktop = Path.Combine(raiz, "desktop.py");
            if (!File.Exists(desktop))
            {
                MostrarError("Falta el archivo desktop.py en:\n" + raiz);
                return;
            }

            var psi = new ProcessStartInfo
            {
                FileName = pythonw,
                Arguments = "\"" + desktop + "\"",
                WorkingDirectory = raiz,
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden
            };

            Process.Start(psi);
        }
        catch (Exception ex)
        {
            MostrarError("No se pudo abrir Clipsito:\n" + ex.Message);
        }
    }

    private static string BuscarProyecto()
    {
        string aqui = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
        string personalizado = Environment.GetEnvironmentVariable("CLIPSITORD_HOME") ?? "";
        string[] candidatos = string.IsNullOrWhiteSpace(personalizado)
            ? new[] { aqui, Path.Combine(aqui, "clipsitord") }
            : new[] { aqui, Path.Combine(aqui, "clipsitord"), personalizado.Trim() };

        foreach (string r in candidatos)
        {
            if (File.Exists(Path.Combine(r, "desktop.py")))
                return r;
        }
        return null;
    }

    private static void MostrarError(string mensaje)
    {
        MessageBox.Show(mensaje, "Clipsito", MessageBoxButtons.OK, MessageBoxIcon.Error);
    }
}
