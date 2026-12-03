# PlatformIO pre-build script: stamps TORQVA_SRC_HASH = first 12 hex of SHA-256 over every firmware source file (src/, lib/torqva_core, platformio.ini).
# Gives a build identity that changes whenever the source does, independent of TORQVA_FW_VERSION.
import hashlib, os
Import("env")
root = env.subst("$PROJECT_DIR")
h = hashlib.sha256()
files = [os.path.join(root, "platformio.ini")]
for base in ("src", os.path.join("lib", "torqva_core")):
    for d, _, fs in os.walk(os.path.join(root, base)):
        for f in fs:
            if f.endswith((".c", ".cpp", ".h", ".hpp", ".ino")):
                files.append(os.path.join(d, f))
for p in sorted(files):
    rel = os.path.relpath(p, root).replace("\\", "/")
    h.update(rel.encode())
    with open(p, "rb") as fh:
        h.update(fh.read().replace(b"\r\n", b"\n"))
env.Append(CPPDEFINES=[("TORQVA_SRC_HASH", env.StringifyMacro(h.hexdigest()[:12]))])
