import os
Import("env")

# include toolchain paths
env.Replace(COMPILATIONDB_INCLUDE_TOOLCHAIN=True)

# will not do that, its on the docs tho so I will keep it commented out
# override compilation DB path
# env.Replace(COMPILATIONDB_PATH=os.path.join("$BUILD_DIR", "compile_commands.json"))

# Newer ESP32 cores bundle their own TinyCBOR (used only by ESP Insights), which clashes at link time
# with the copy inside Arduino_CloudUtils that ArduinoIoTCloud is built against. Link only the latter.
CORE_TINYCBOR = "espressif__cbor"

libs_to_link = [lib for lib in env["LIBS"] if lib != CORE_TINYCBOR]
env.Replace(LIBS=libs_to_link)
