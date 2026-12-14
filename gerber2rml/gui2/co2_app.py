"""``srm-cam-co2``: SRM-CAM opened on the CO2 laser's page (GCC Spirit).

    srm-cam-co2                    the window, on the CO2 page
    srm-cam-co2 <gerber-folder>    that board loaded too (Board stencil)
"""
import argparse
import sys
from pathlib import Path


def main(argv=None):
    ap = argparse.ArgumentParser(prog="srm-cam-co2", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", nargs="?", type=Path, help="a KiCad Gerber folder")
    a = ap.parse_args(argv)
    from gerber2rml.gui2 import app as main_app
    argv = sys.argv[:1] + ([str(a.folder)] if a.folder is not None else [])
    return main_app.main(argv, start_on="co2")


if __name__ == "__main__":
    sys.exit(main())
