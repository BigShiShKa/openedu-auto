"""Create a Unicode shell link even when the project path uses Cyrillic."""

import sys
from pathlib import Path

import pythoncom
from win32com.shell import shell, shellcon

root = Path(__file__).resolve().parents[1]
folder = "dist-next" if "--updated" in sys.argv else "dist"
exe = (root / folder / "OpenEduAuto/OpenEduAuto.exe").resolve(strict=True)
desktop = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0))
link = pythoncom.CoCreateInstance(
    shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink
)
link.SetPath(str(exe))
link.SetWorkingDirectory(str(root))
link.SetDescription("OpenEdu Auto")
link.QueryInterface(pythoncom.IID_IPersistFile).Save(
    str(desktop / "OpenEdu Auto.lnk"), True
)
