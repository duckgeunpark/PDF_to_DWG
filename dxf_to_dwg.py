"""
DXF -> DWG converter using the free ODA File Converter via the ezdxf addon.

Prerequisite (one-time):
    Install "ODA File Converter" (free) from:
        https://www.opendesign.com/guestfiles/oda_file_converter
    Default install path expected by ezdxf:
        C:\\Program Files\\ODA\\ODAFileConverter\\ODAFileConverter.exe

Usage:
    python dxf_to_dwg.py page1.dxf            -> page1.dwg
    python dxf_to_dwg.py page1.dxf out.dwg
"""
import sys
import os
from ezdxf.addons import odafc


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    dxf_path = sys.argv[1]
    dwg_path = sys.argv[2] if len(sys.argv) > 2 else \
        os.path.splitext(dxf_path)[0] + ".dwg"

    if not odafc.is_installed():
        print("ERROR: ODA File Converter not found.")
        print("Expected at:", odafc.get_win_exec_path())
        print("Download (free): "
              "https://www.opendesign.com/guestfiles/oda_file_converter")
        sys.exit(2)

    import ezdxf
    doc = ezdxf.readfile(dxf_path)
    # version: ACAD2018 / ACAD2013 / ACAD2010 / ACAD2007 ...
    odafc.export_dwg(doc, dwg_path, version="ACAD2018", replace=True)
    print("Saved", dwg_path)


if __name__ == "__main__":
    main()
