// PriceTec.exe: ícono en la bandeja de Windows que mantiene la interfaz siempre encendida.
//
//   PriceTec.exe                   abre la interfaz (y deja el ícono en la bandeja)
//   PriceTec.exe --oculto          solo el ícono, sin abrir el navegador (lo usa el inicio con Windows)
//   PriceTec.exe --activar-inicio  inicia PriceTec al iniciar sesión en Windows
//   PriceTec.exe --quitar-inicio   deja de iniciarlo con Windows
//
// Se compila con compilar_exe.ps1 (usa el compilador de C# que trae Windows; no requiere instalar nada).
// Escrito en C# 5 para que lo acepte ese compilador.

using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: System.Reflection.AssemblyTitle("PriceTec")]
[assembly: System.Reflection.AssemblyDescription("Alertas de precios de SoloTodo")]
[assembly: System.Reflection.AssemblyProduct("PriceTec")]
[assembly: System.Reflection.AssemblyVersion("1.0.0.0")]
[assembly: System.Reflection.AssemblyFileVersion("1.0.0.0")]

namespace PriceTec
{
    static class Programa
    {
        [STAThread]
        static void Main(string[] args)
        {
            bool oculto = Array.IndexOf(args, "--oculto") >= 0;
            if (Array.IndexOf(args, "--activar-inicio") >= 0) { Inicio.Activar(true); return; }
            if (Array.IndexOf(args, "--quitar-inicio") >= 0) { Inicio.Activar(false); return; }

            bool primero;
            using (var mutex = new Mutex(true, @"Local\PriceTec.Bandeja", out primero))
            {
                if (!primero)
                {
                    // Ya hay un ícono en la bandeja: solo se abre la interfaz
                    if (!oculto) Servidor.AbrirNavegador();
                    return;
                }
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new Bandeja(!oculto));
            }
        }
    }

    /// <summary>El servidor local de la interfaz (interfaz.py), que corre con Python.</summary>
    static class Servidor
    {
        public static readonly string Carpeta = AppDomain.CurrentDomain.BaseDirectory;
        static readonly object candado = new object();
        static Process proceso;

        /// <summary>Puerto donde responde PriceTec, o 0 si no está corriendo.</summary>
        public static int Puerto()
        {
            for (int p = 8791; p < 8800; p++)
            {
                try
                {
                    var req = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + p + "/api/ping");
                    req.Timeout = 1500;
                    req.Proxy = null;
                    using (var r = req.GetResponse())
                    using (var sr = new StreamReader(r.GetResponseStream()))
                        if (sr.ReadToEnd().Contains("\"pricetec\"")) return p;
                }
                catch { }
            }
            return 0;
        }

        static string Python()
        {
            foreach (var d in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'))
            {
                try
                {
                    var dir = d.Trim();
                    if (dir.Length == 0) continue;
                    var f = Path.Combine(dir, "pythonw.exe");
                    if (File.Exists(f)) return f;
                }
                catch { }
            }
            return "pyw.exe";  // lanzador de python.org
        }

        /// <summary>Inicia la interfaz si no está corriendo. Devuelve false si no se pudo.</summary>
        public static bool Asegurar()
        {
            lock (candado)
            {
                if (Puerto() != 0) return true;
                if (proceso != null && !proceso.HasExited) return true;  // está arrancando
                var script = Path.Combine(Carpeta, "interfaz.py");
                if (!File.Exists(script)) return false;
                try
                {
                    var psi = new ProcessStartInfo(Python(), "\"" + script + "\" --siempre --no-abrir");
                    psi.WorkingDirectory = Carpeta;
                    psi.UseShellExecute = false;
                    psi.CreateNoWindow = true;
                    proceso = Process.Start(psi);
                    return true;
                }
                catch
                {
                    return false;
                }
            }
        }

        /// <summary>Espera a que la interfaz responda y la abre en el navegador predeterminado.</summary>
        public static void AbrirNavegador()
        {
            for (int i = 0; i < 40; i++)
            {
                int p = Puerto();
                if (p != 0)
                {
                    Process.Start("http://127.0.0.1:" + p + "/");
                    return;
                }
                if (i == 0 && !Asegurar()) break;
                Thread.Sleep(500);
            }
            MessageBox.Show("No se pudo iniciar PriceTec.\n\nRevisa que Python esté instalado y que " +
                "PriceTec.exe esté en la misma carpeta que interfaz.py.", "PriceTec",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
        }

        public static string Post(string ruta, int timeoutMs)
        {
            int p = Puerto();
            if (p == 0) return null;
            var req = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + p + ruta);
            req.Method = "POST";
            req.Proxy = null;
            req.Timeout = timeoutMs;
            req.ContentType = "application/json";
            req.Headers.Add("X-PriceTec", "1");
            var cuerpo = Encoding.UTF8.GetBytes("{}");
            req.ContentLength = cuerpo.Length;
            using (var s = req.GetRequestStream()) s.Write(cuerpo, 0, cuerpo.Length);
            using (var r = req.GetResponse())
            using (var sr = new StreamReader(r.GetResponseStream(), Encoding.UTF8))
                return sr.ReadToEnd();
        }

        public static void Detener()
        {
            try { Post("/api/salir", 3000); } catch { }
            for (int i = 0; i < 10 && Puerto() != 0; i++) Thread.Sleep(300);
            try { if (proceso != null && !proceso.HasExited) proceso.Kill(); } catch { }
        }
    }

    /// <summary>Inicio automático al iniciar sesión (clave Run del usuario, sin permisos de administrador).</summary>
    static class Inicio
    {
        const string RUN = @"Software\Microsoft\Windows\CurrentVersion\Run";
        const string NOMBRE = "PriceTec";

        public static bool Activo()
        {
            using (var k = Registry.CurrentUser.OpenSubKey(RUN))
                return k != null && k.GetValue(NOMBRE) != null;
        }

        public static void Activar(bool activar)
        {
            using (var k = Registry.CurrentUser.CreateSubKey(RUN))
            {
                if (activar) k.SetValue(NOMBRE, "\"" + Application.ExecutablePath + "\" --oculto");
                else k.DeleteValue(NOMBRE, false);
            }
        }
    }

    /// <summary>El ícono de la bandeja y su menú.</summary>
    class Bandeja : ApplicationContext
    {
        readonly NotifyIcon icono = new NotifyIcon();
        readonly ToolStripMenuItem itemInicio;
        readonly ToolStripMenuItem itemRevisar;
        readonly System.Windows.Forms.Timer vigilante = new System.Windows.Forms.Timer();
        bool saliendo;

        public Bandeja(bool abrir)
        {
            var menu = new ContextMenuStrip();
            var itemAbrir = new ToolStripMenuItem("Abrir PriceTec", null, delegate { EnSegundoPlano(Servidor.AbrirNavegador); });
            itemAbrir.Font = new Font(itemAbrir.Font, FontStyle.Bold);
            itemRevisar = new ToolStripMenuItem("Revisar precios ahora", null, delegate { Revisar(); });
            itemInicio = new ToolStripMenuItem("Iniciar con Windows", null, delegate
            {
                Inicio.Activar(!Inicio.Activo());
                itemInicio.Checked = Inicio.Activo();
            });
            menu.Items.Add(itemAbrir);
            menu.Items.Add(itemRevisar);
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add(itemInicio);
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add(new ToolStripMenuItem("Salir", null, delegate { Salir(); }));
            menu.Opening += delegate { itemInicio.Checked = Inicio.Activo(); };

            icono.Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            icono.Text = "PriceTec: vigilando precios";
            icono.ContextMenuStrip = menu;
            icono.MouseClick += (s, e) => { if (e.Button == MouseButtons.Left) EnSegundoPlano(Servidor.AbrirNavegador); };
            icono.Visible = true;

            // Si la interfaz se cae (o la cerró otra ventana), se vuelve a iniciar
            vigilante.Interval = 30000;
            vigilante.Tick += delegate { if (!saliendo) EnSegundoPlano(delegate { Servidor.Asegurar(); }); };
            vigilante.Start();

            EnSegundoPlano(delegate
            {
                if (abrir) Servidor.AbrirNavegador();
                else Servidor.Asegurar();
            });

            if (abrir && PrimeraVez())
                icono.ShowBalloonTip(8000, "PriceTec está en la bandeja",
                    "Queda encendido aquí. Clic para abrirlo; clic derecho para revisar, iniciar con Windows o salir.",
                    ToolTipIcon.Info);
        }

        static void EnSegundoPlano(ThreadStart accion)
        {
            var t = new Thread(accion);
            t.IsBackground = true;
            t.Start();
        }

        static bool PrimeraVez()
        {
            using (var k = Registry.CurrentUser.CreateSubKey(@"Software\PriceTec"))
            {
                if (k.GetValue("BandejaVista") != null) return false;
                k.SetValue("BandejaVista", 1);
                return true;
            }
        }

        void Revisar()
        {
            itemRevisar.Enabled = false;
            icono.Text = "PriceTec: revisando precios…";
            EnSegundoPlano(delegate
            {
                string resultado;
                try { resultado = Servidor.Post("/api/revisar", 300000) != null ? "ok" : "sin-servidor"; }
                catch { resultado = "error"; }
                icono.ContextMenuStrip.BeginInvoke((MethodInvoker)delegate
                {
                    itemRevisar.Enabled = true;
                    icono.Text = "PriceTec: vigilando precios";
                    if (resultado == "ok")
                        icono.ShowBalloonTip(4000, "PriceTec", "Revisión terminada. Si hubo cambios, verás sus avisos.", ToolTipIcon.Info);
                    else
                        icono.ShowBalloonTip(4000, "PriceTec", "No se pudo revisar ahora. Se reintentará en la próxima revisión automática.", ToolTipIcon.Warning);
                });
            });
        }

        void Salir()
        {
            saliendo = true;
            vigilante.Stop();
            icono.Visible = false;
            Servidor.Detener();
            icono.Dispose();
            ExitThread();
        }
    }
}
