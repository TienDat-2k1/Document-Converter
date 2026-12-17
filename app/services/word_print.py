"""Render an exported Word file using an installed offline print engine."""
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from app.core.models import DocumentError

WORD_PDF = r"""
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public class WordWindow {
    public delegate bool Callback(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumWindows(Callback f,IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr h,Callback f,IntPtr l);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h,out uint pid);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int GetClassName(IntPtr h,StringBuilder s,int n);
    [DllImport("oleacc.dll")] static extern int AccessibleObjectFromWindow(IntPtr h,uint id,ref Guid iid,[MarshalAs(UnmanagedType.IDispatch)] out object obj);
    public static object Find(int pid) {
        object obj=null;
        EnumWindows((h,l)=>{uint p;GetWindowThreadProcessId(h,out p);if(p!=pid)return true;
            EnumChildWindows(h,(ch,t)=>{StringBuilder s=new StringBuilder(100);GetClassName(ch,s,100);
                if(s.ToString()=="_WwG"){Guid g=new Guid("00020400-0000-0000-C000-000000000046");
                   AccessibleObjectFromWindow(ch,0xfffffff0,ref g,out obj);}
                return obj==null;},IntPtr.Zero);
            return obj==null;},IntPtr.Zero);
        return obj;
    }
}
'@
$window = $null
for ($i = 0; $i -lt 60 -and $null -eq $window; $i++) {
    Start-Sleep -Milliseconds 250
    $window = [WordWindow]::Find([int]$env:DCP_WORD_PID)
}
if ($null -eq $window) { throw 'Word document unavailable' }
$doc = $window.Document
if ($doc.FullName -ne $env:DCP_PRINT_DOC) { throw 'Unexpected Word document' }
$doc.Application.DisplayAlerts = 0
$doc.ExportAsFixedFormat($env:DCP_PRINT_PDF, 17)
$doc.Application.Quit(0)
"""


def render_print(source):
    """The caller keeps the temporary directory alive while its viewer reads the PDF."""
    session = TemporaryDirectory(prefix="dcpro-print-", ignore_cleanup_errors=True)
    directory = Path(session.name)
    target = directory / "document.pdf"
    word = None
    try:
        document = directory / "document.docx"
        shutil.copyfile(source, document)
        office = shutil.which("soffice") or next((str(path) for path in
            (Path(os.environ.get("ProgramFiles", "")) / "LibreOffice/program/soffice.exe",) if path.is_file()), None)
        env = os.environ.copy()
        if office:
            command = [office, "-env:UserInstallation=" + (directory / "profile").as_uri(),
                       "--headless", "--convert-to", "pdf", "--outdir", str(directory), str(document)]
        elif os.name == "nt":
            executable = shutil.which("winword") or next((str(p) for key in ("ProgramFiles", "ProgramFiles(x86)")
                for p in (Path(os.environ.get(key, "")) / "Microsoft Office/root/Office16/WINWORD.EXE",)
                if p.is_file()), None)
            if not executable:
                raise DocumentError("Install Microsoft Word or LibreOffice to preview the print layout.")
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = 0
            word = subprocess.Popen([executable, "/a", "/q", "/n", str(document)], startupinfo=startup)
            env.update(DCP_WORD_PID=str(word.pid), DCP_PRINT_DOC=str(document), DCP_PRINT_PDF=str(target))
            command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-Command", WORD_PDF]
        else:
            raise DocumentError("Install LibreOffice to preview the print layout.")
        run = subprocess.run(command, env=env, capture_output=True, timeout=120,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if run.returncode or not target.is_file():
            raise DocumentError("The local office application could not render this DOCX.")
        return session, target
    except BaseException:
        if word is not None and word.poll() is None:
            word.kill()
            word.wait()
        session.cleanup()
        raise
