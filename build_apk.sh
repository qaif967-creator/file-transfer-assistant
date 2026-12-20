#!/usr/bin/env bash
# 手工构建 APK（不用 Gradle，避免联网拉 AGP）
set -e

# 可用环境变量覆盖默认值，方便本地/云端（GitHub Actions）复用
ROOT="${ROOT:-/c/Users/25802/WorkBuddy/2026-12-13-14-06-43}"
SDK="${ANDROID_SDK:-/c/Users/25802/.workbuddy/binaries/android/sdk}"
JDK="${JDK_HOME:-/c/Users/25802/.workbuddy/binaries/android/jdk-17.0.21.1+2}"
BT="$SDK/build-tools/34.0.0"
ANDROID_JAR=$SDK/platforms/android-34/android.jar
OUT=$ROOT/android/build_out
JAVA="$JDK/bin/java.exe"
JAVAC="$JDK/bin/javac.exe"
APK_OUT="$ROOT/dist/文件传输助手.apk"

rm -rf "$OUT"
mkdir -p "$OUT/classes" "$OUT/dex"

echo "[1/6] 编译资源"
"$BT/aapt2.exe" compile --dir "$ROOT/android/res" -o "$OUT/res.zip"

echo "[2/6] 链接资源与清单"
"$BT/aapt2.exe" link -o "$OUT/app-unsigned.apk" \
  -I "$ANDROID_JAR" \
  --manifest "$ROOT/android/AndroidManifest.xml" \
  --min-sdk-version 24 --target-sdk-version 34 \
  --auto-add-overlay \
  -R "$OUT/res.zip"

echo "[3/6] 编译 Java"
"$JAVAC" -encoding UTF-8 -source 8 -target 8 -bootclasspath "$ANDROID_JAR" \
  -d "$OUT/classes" $(find "$ROOT/android/src" -name '*.java')

echo "[4/6] 生成 dex"
"$JAVA" -cp "$BT/lib/d8.jar" com.android.tools.r8.D8 \
  --min-api 24 --lib "$ANDROID_JAR" --output "$OUT/dex" \
  $(find "$OUT/classes" -name '*.class')

echo "[5/6] 合并 dex 进 APK"
python - <<'PY'
import zipfile, os
root = os.environ.get("ROOT") or r"C:\Users\25802\WorkBuddy\2026-12-13-14-06-43"
out = os.path.join(root, "android", "build_out")
src = os.path.join(out, "app-unsigned.apk")
dst = os.path.join(out, "app-with-dex.apk")
dex = os.path.join(out, "dex", "classes.dex")
with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
    for item in zin.infolist():
        zout.writestr(item, zin.read(item.filename))
    zout.write(dex, "classes.dex")
print("[5/6] wrote", dst)
PY

echo "[6/6] 对齐并签名"
KEYSTORE="${KEYSTORE:-$ROOT/android/keystore.jks}"
KS_PASS="${KS_PASS:-android}"
KEY_PASS="${KEY_PASS:-android}"
KS_ALIAS="${KS_ALIAS:-filetransfer}"

# apksigner(Java) 在 Windows 上遇到含中文的路径会报 Bad pathname：
# 统一先签名到纯 ASCII 的临时文件，再用 shell 复制成中文名正式产物。
if command -v cygpath >/dev/null 2>&1; then
  KEYSTORE="$(cygpath -m "$KEYSTORE")"
  ALIGNED_IN="$(cygpath -m "$OUT/app-aligned.apk")"
  SIGNED_TMP="$(cygpath -m "$OUT/app-signed.apk")"
else
  KEYSTORE="${KEYSTORE//\\//}"
  ALIGNED_IN="$OUT/app-aligned.apk"
  SIGNED_TMP="$OUT/app-signed.apk"
fi

"$BT/zipalign.exe" -p -f 4 "$OUT/app-with-dex.apk" "$OUT/app-aligned.apk"
"$JAVA" -jar "$BT/lib/apksigner.jar" sign \
  --ks "$KEYSTORE" \
  --ks-pass "pass:$KS_PASS" --key-pass "pass:$KEY_PASS" --ks-key-alias "$KS_ALIAS" \
  --out "$SIGNED_TMP" "$ALIGNED_IN"

"$JAVA" -jar "$BT/lib/apksigner.jar" verify --verbose "$SIGNED_TMP" | head -6

mkdir -p "$ROOT/dist"
cp -f "$OUT/app-signed.apk" "$APK_OUT"
echo "构建完成: $APK_OUT"
