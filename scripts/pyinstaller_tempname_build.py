from __future__ import annotations

import os
import sys


def main() -> int:
    from PyInstaller.__main__ import run

    if sys.platform.startswith("win"):
        from PyInstaller.building import api
        from PyInstaller.utils import misc as miscutils

        original_assemble = api.EXE.assemble

        def patched_assemble(self):
            if not str(self.name).lower().endswith(".exe"):
                return original_assemble(self)

            original_name = self.name
            temp_name = original_name + ".notanexecutable"
            self.name = temp_name
            try:
                if os.path.exists(temp_name):
                    os.remove(temp_name)
                result = original_assemble(self)
                if os.path.exists(original_name):
                    os.remove(original_name)
                os.replace(temp_name, original_name)
                self.name = original_name
                self.mtm = miscutils.mtime(original_name)
                return result
            finally:
                self.name = original_name

        api.EXE.assemble = patched_assemble
        print("[patch] temp-name EXE build enabled")

    run(sys.argv[1:])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
