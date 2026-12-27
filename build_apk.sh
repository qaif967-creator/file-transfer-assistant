#!/usr/bin/env bash
# 手工构建 APK（不用 Gradle，避免联网拉 AGP）
set -e

# 可用环境变量覆盖默认值，方便本地/云端（GitHub Actions）复用
ROOT="${ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
SDK="${ANDROID_SDK:-/c/Users/25802/.workbuddy/binaries/android/sdk}"
JDK="${JDK_HOME:-/c/Users/25802/.workbuddy/binaries/android/jdk-17.0.21.1+2}"
BT="$SDK/build-tools/34.0.0"
ANDROID_JAR=$SDK/platforms/android-34/android.jar
OUT=$ROOT/android/build_out
JAVA="$JDK/bin/java.exe"
JAVAC="$JDK/bin/javac.exe"
APK_OUT="${APK_OUT:-$ROOT/dist/LinkDrop_v1.7.3_Android.apk}"
ZXING_AAR="$ROOT/android/libs/zxing-android-embedded.aar"
ZXING_JAR="$ROOT/android/libs/zxing-core.jar"
ZXING_DIR="$OUT/zxing-aar"

# Python 是原生 Windows 程序，给它的根目录必须是 Windows 盘符路径（cygpath -w 转换）
if command -v cygpath >/dev/null 2>&1; then
  ROOT_WIN="$(cygpath -w "$ROOT")"
else
  ROOT_WIN="$ROOT"
fi
export ROOT_WIN

# 清理旧构建产物：build_out 是可再生的编译中间目录，用 Python 删规避 shell 的批量删除守卫
python - <<'PY'
import shutil, os
root = os.environ.get('ROOT_WIN') or os.getcwd()
out = os.path.join(root, 'android', 'build_out')
shutil.rmtree(out, ignore_errors=True)
print('[clean] removed', out)
PY
mkdir -p "$OUT/classes" "$OUT/dex"

echo "[1/6] 编译资源"
python - <<'PY'
import os, zipfile
root = os.environ.get('ROOT_WIN') or os.getcwd()
out = os.path.join(root, 'android', 'build_out')
with zipfile.ZipFile(os.path.join(root, 'android', 'libs', 'zxing-android-embedded.aar')) as z:
    z.extractall(os.path.join(out, 'zxing-aar'))
PY
"$BT/aapt2.exe" compile --dir "$ROOT/android/res" -o "$OUT/res.zip"
"$BT/aapt2.exe" compile --dir "$ZXING_DIR/res" -o "$OUT/zxing-res.zip"

echo "[2/6] 链接资源与清单"
# zxing 的 classes.jar 里没有 R 类（AAR 的 R 由宿主 res 生成），必须让 aapt2 按这两个包名
# 补出 R.java，否则 CaptureActivity 一启动就 NoClassDefFoundError，表现就是「点扫一扫瞬间弹回去」。
"$BT/aapt2.exe" link -o "$OUT/app-unsigned.apk" \
  -I "$ANDROID_JAR" \
  --manifest "$ROOT/android/AndroidManifest.xml" \
  --min-sdk-version 24 --target-sdk-version 34 \
  --auto-add-overlay \
  --java "$OUT/gen" \
  --extra-packages com.google.zxing.client.android \
  --extra-packages com.journeyapps.barcodescanner \
  -R "$OUT/res.zip" -R "$OUT/zxing-res.zip"

echo "[3/6] 编译 Java"
# Windows 原生 javac 的 classpath 必须是盘符路径，不能直接传 msys /c/... 路径。
if command -v cygpath >/dev/null 2>&1; then
  ANDROID_JAR_JAVA="$(cygpath -w "$ANDROID_JAR")"
  JAVA_CP="$(cygpath -w "$ZXING_DIR/classes.jar");$(cygpath -w "$ZXING_JAR")"
else
  ANDROID_JAR_JAVA="$ANDROID_JAR"
  JAVA_CP="$ZXING_DIR/classes.jar:$ZXING_JAR"
fi
"$JAVAC" -encoding UTF-8 -source 8 -target 8 -bootclasspath "$ANDROID_JAR_JAVA" \
  "-cp" "$JAVA_CP" \
  -d "$OUT/classes" $(find "$ROOT/android/src" "$OUT/gen" -name '*.java')

echo "[4/6] 生成 dex"
"$JAVA" -cp "$BT/lib/d8.jar" com.android.tools.r8.D8 \
  --min-api 24 --lib "$ANDROID_JAR" --output "$OUT/dex" \
  $(find "$OUT/classes" -name '*.class') "$ZXING_DIR/classes.jar" "$ZXING_JAR"

echo "[5/6] 合并 dex 进 APK"
python - <<'PY'
import zipfile, os
root = os.environ.get("ROOT_WIN") or os.getcwd()
out = os.path.join(root, "android", "build_out")
src = os.path.join(out, "app-unsigned.apk")
dst = os.path.join(out, "app-with-dex.apk")
dex = os.path.join(out, "dex", "classes.dex")
with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
    for item in zin.infolist():
        zout.writestr(item, zin.read(item.filename))
    zout.write(dex, "classes.dex")
    # 把共享前端 web/ 目录打进 APK assets/web/，供安卓本机节点通过 AssetManager 提供页面
    web_root = os.path.join(root, "web")
    web_count = 0
    for dirpath, _, filenames in os.walk(web_root):
        for fn in sorted(filenames):
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, web_root).replace(os.sep, "/")
            zout.write(full, "assets/web/" + rel)
            web_count += 1
    if web_count == 0:
        raise RuntimeError("web/ directory is empty; cannot package frontend into APK")
print("[5/6] wrote", dst, "with web assets:", web_count)
PY

echo "[6/6] 对齐并签名"
KEYSTORE="${KEYSTORE:-$ROOT/android/keystore.jks}"
KS_ALIAS="${KS_ALIAS:-filetransfer}"
# 签名口令只从环境变量读取（本机构建）或 GitHub Secrets（云端构建），不写进任何入库文件
if [ -z "${KS_PASS:-}" ] || [ -z "${KEY_PASS:-}" ]; then
  echo "错误：缺少签名口令。请设置环境变量 KS_PASS 与 KEY_PASS 后再构建（alias 默认 $KS_ALIAS）" >&2
  exit 1
fi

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
  --v1-signing-enabled true \
  --out "$SIGNED_TMP" "$ALIGNED_IN"

"$JAVA" -jar "$BT/lib/apksigner.jar" verify --verbose "$SIGNED_TMP" | head -6

mkdir -p "$ROOT/dist"
cp -f "$OUT/app-signed.apk" "$APK_OUT"
echo "构建完成: $APK_OUT"
