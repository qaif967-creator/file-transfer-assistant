package com.filetransfer.app;

import android.Manifest;
import android.animation.Animator;
import android.animation.AnimatorListenerAdapter;
import android.animation.ValueAnimator;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.PendingIntent;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.IntentSender;
import android.content.SharedPreferences;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.content.res.AssetFileDescriptor;
import android.database.Cursor;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.drawable.ColorDrawable;
import android.media.MediaScannerConnection;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.CancellationSignal;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.provider.MediaStore;
import android.provider.OpenableColumns;
import android.provider.Settings;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowInsetsAnimationControlListener;
import android.view.WindowInsetsAnimationController;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.view.animation.DecelerateInterpolator;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.MimeTypeMap;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;
import android.window.BackEvent;
import android.window.OnBackAnimationCallback;
import android.window.OnBackInvokedCallback;
import android.window.OnBackInvokedDispatcher;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.HttpURLConnection;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Random;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

import org.json.JSONArray;
import org.json.JSONObject;


/**
 * LinkDrop（手机 / 平板端）
 *
 * 收到即原名直存：图片视频进系统相册 Pictures/LinkDrop，
 * 其他文件进 Download/LinkDrop，不再走 App 私有缓存 + 二次「保存」。
 */
public class MainActivity extends Activity {

    private static final int DISCOVERY_PORT = 53317;
    private static final int FILE_REQUEST = 1001;
    private static final int PERM_REQUEST = 2001;
    private static final int REQ_CAMERA_QR = 2002;
    private static final int REQ_SCAN_QR = 1002;
    private static final String PREF = "filetransfer";
    private static final String KEY_SERVER = "server";
    private static final String KEY_DEVICE_NAME = "device_name";
    private static final String KEY_LOCAL_PENDING = "local_pending";
    private static final String KEY_LOCAL_MAP = "local_map";
    private static final String KEY_RECEIVED_MAP = "received_map";
    private static final String DIR_NAME = "LinkDrop";

    private FrameLayout root;
    private LinearLayout connectScreen;
    private EditText addrInput;
    private TextView statusText;
    private WebView web;

    private ValueCallback<Uri[]> fileCallback;
    private SharedPreferences prefs;
    private final Handler ui = new Handler(Looper.getMainLooper());
    // 连接看门狗：到点还没加载出页面就退回手动页，别让人对着白屏干等
    private Runnable connectWatchdog = null;
    private int connectSeq = 0;
    private boolean pageReady = false;
    private String lastAddr = "";
    private volatile boolean discovering = false;
    private Thread discoveryThread;
    private String serverHost = "";

    // 分享进来的待发送内容
    private String senderId = "";
    private final ArrayList<Uri> pendingUris = new ArrayList<>();
    private String pendingText = null;

    // 分享发送进度面板
    private LinearLayout sharePanel;
    private TextView shareTitle;
    private TextView shareName;
    private TextView sharePercent;
    private ProgressBar shareBar;
    private Button shareDoneBtn;
    private volatile boolean shareBusy = false;

    // 返回键：2 秒内连滑两次才退出
    private long lastBackTime = 0L;
    // 等用户在系统设置里打开「安装未知应用」后回来继续安装的 apk
    private Uri pendingInstallUri = null;
    private String pendingInstallName = "app.apk";

    /** 安装相关：走系统安装会话（PackageInstaller），不再依赖隐式 ACTION_VIEW */
    private static final String TAG_INSTALL = "APK_INSTALL";
    private static final String ACTION_INSTALL_COMMIT = "com.filetransfer.app.ACTION_INSTALL_COMMIT";

    private final ExecutorService installExecutor = Executors.newSingleThreadExecutor();
    private final AtomicBoolean installWriting = new AtomicBoolean(false);
    private int activeInstallSessionId = -1;
    // 接收文件用的后台线程池（手动保存/分享用，最多同时 2 个）
    private final ExecutorService saveExec = Executors.newFixedThreadPool(2);
    // 自动接收单独串行，最多 1 个：新文件不会把带宽和下载通道全占满
    private final ExecutorService autoRecvExec = Executors.newSingleThreadExecutor();
    // 用户点开触发的接收走优先通道，排到所有后台自动接收前面
    private final ExecutorService saveHighExec = Executors.newSingleThreadExecutor();
    // 正在下载 / 排队中的消息：防止同一文件重复下载；用户中途点开时下完自动打开
    private final Set<String> recvActive = Collections.synchronizedSet(new HashSet<String>());
    private final Set<String> recvWantOpen = Collections.synchronizedSet(new HashSet<String>());

    // 安全区：Edge-to-Edge 之后要把状态栏 / 导航栏高度注入给网页
    private int insetTop = 0;
    private int insetBottom = 0;
    // 状态栏隐藏期间 insets 会变成 0，这里记住最后一次真实高度，动画时要用
    private int lastStatusBarTop = 0;

    // 预测式返回（Android 13+）：回调对象随版本不同，用 Object 存
    private Object backCallback = null;
    // 图片全屏预览是否打开：打开时侧滑返回要走「实时跟手」而不是普通返回
    private volatile boolean previewOpen = false;

    // 状态栏渐进淡入淡出动画（Android 11+），同一时刻只允许一个
    private CancellationSignal barSignal = null;
    private boolean barShown = true;
    private Runnable barFallback = null;
    private int barGen = 0;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = getSharedPreferences(PREF, MODE_PRIVATE);
        senderId = initSenderId();
        applySystemBars();
        buildUi();
        setupBackHandler();
        handleShareIntent(getIntent());
        // Activity 被系统回收重建后，安装结果仍可能在这里补回来
        handleInstallResultIntent(getIntent());
        requestLegacyStoragePermission();
        if (Build.VERSION.SDK_INT >= 33) {
            try {
                if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                    requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 2007);
                }
            } catch (Exception ignored) {
            }
        }

        // v1.7.0 去中心自托管：每台安卓本机运行节点服务，WebView 始终加载本机 127.0.0.1 页面。
        // 没有电脑、其它手机离线都不影响本机打开聊天和本地记录；同一设备圈内节点自动互相同步。
        try {
            AndroidNodeRuntime rt = AndroidNodeRuntime.get(this);
            rt.ensureStarted(deviceName());
            NodeService.start(this);
            rt.kickSync();
            maybeAskBatteryOptimization();
            loadServer(rt.getLocalBaseUrl());
        } catch (Exception e) {
            Log.e("LinkDrop", "本机节点启动失败", e);
            showConnect(true);
            statusText.setText("本机节点启动失败：" + e.getMessage());
        }
    }

    /** First-run hint: allow background sync so files arrive while the app is not open. */
    private void maybeAskBatteryOptimization() {
        if (Build.VERSION.SDK_INT < 23) return;
        if (prefs.getBoolean("battery_prompt_done", false)) return;
        try {
            PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
            if (pm != null && pm.isIgnoringBatteryOptimizations(getPackageName())) {
                prefs.edit().putBoolean("battery_prompt_done", true).apply();
                return;
            }
        } catch (Exception ignored) {
        }
        ui.postDelayed(new Runnable() {
            @Override public void run() {
                if (isFinishing()) return;
                try {
                    new AlertDialog.Builder(MainActivity.this)
                            .setTitle("保持后台收发")
                            .setMessage("允许 LinkDrop 在后台运行，锁屏或不打开 App 时也能自动接收电脑发来的文件。")
                            .setPositiveButton("去设置", new android.content.DialogInterface.OnClickListener() {
                                @Override public void onClick(android.content.DialogInterface d, int w) {
                                    prefs.edit().putBoolean("battery_prompt_done", true).apply();
                                    try {
                                        startActivity(new Intent(
                                                Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                                                Uri.parse("package:" + getPackageName())));
                                    } catch (Exception e) {
                                        try {
                                            startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                                                    Uri.parse("package:" + getPackageName())));
                                        } catch (Exception ignored) {
                                        }
                                    }
                                }
                            })
                            .setNegativeButton("以后再说", new android.content.DialogInterface.OnClickListener() {
                                @Override public void onClick(android.content.DialogInterface d, int w) {
                                    prefs.edit().putBoolean("battery_prompt_done", true).apply();
                                }
                            })
                            .show();
                } catch (Exception ignored) {
                }
            }
        }, 1200);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleShareIntent(intent);
        handleInstallResultIntent(intent);
        if (serverHost != null && serverHost.length() > 0) {
            processPending();
        }
    }

    private String initSenderId() {
        String id = prefs.getString("sender_id", "");
        if (id == null || id.length() == 0) {
            String chars = "abcdefghijklmnopqrstuvwxyz0123456789";
            StringBuilder sb = new StringBuilder();
            Random random = new Random();
            for (int i = 0; i < 8; i++) {
                sb.append(chars.charAt(random.nextInt(chars.length())));
            }
            id = sb.toString();
            prefs.edit().putString("sender_id", id).apply();
        }
        return id;
    }

    private String deviceName() {
        String n = prefs.getString(KEY_DEVICE_NAME, "");
        if (n == null || n.length() == 0) {
            n = isTablet() ? "平板" : "手机";
        }
        return n;
    }

    private boolean isTablet() {
        return (getResources().getConfiguration().screenLayout
                & android.content.res.Configuration.SCREENLAYOUT_SIZE_MASK)
                >= android.content.res.Configuration.SCREENLAYOUT_SIZE_LARGE;
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density + 0.5f);
    }

    // ================= 沉浸式：状态栏永久透明 =================
    /**
     * Edge-to-Edge：内容延伸到状态栏和挖孔区下方，statusBarColor 写死 TRANSPARENT。
     * 全工程只有这一处设置状态栏背景色，之后任何地方都不再修改，
     * 所以图片预览进出时不会有黑白变色割裂感。
     */
    private void applySystemBars() {
        try {
            Window w = getWindow();
            w.setStatusBarColor(Color.TRANSPARENT);
            w.setNavigationBarColor(Color.TRANSPARENT);
            w.setBackgroundDrawable(new ColorDrawable(0xFFF2F3F5));

            if (Build.VERSION.SDK_INT >= 28) {
                WindowManager.LayoutParams lp = w.getAttributes();
                lp.layoutInDisplayCutoutMode =
                        WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
                w.setAttributes(lp);
            }
            if (Build.VERSION.SDK_INT >= 30) {
                w.setDecorFitsSystemWindows(false);
            } else {
                // Android 10 及以下没有 setDecorFitsSystemWindows，只能靠布局标志把内容顶到状态栏下
                w.getDecorView().setSystemUiVisibility(
                        View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                                | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
            }
            applyBarAppearance(true);
        } catch (Exception ignored) {
        }
    }

    /**
     * 只负责状态栏 / 导航栏图标的深浅，light=true 为深色图标。
     * 全程保持深色图标，淡入淡出时不会出现颜色跳变。
     */
    private void applyBarAppearance(final boolean light) {
        try {
            Window w = getWindow();
            if (Build.VERSION.SDK_INT >= 30) {
                WindowInsetsController c = w.getInsetsController();
                if (c != null) {
                    c.setSystemBarsBehavior(
                            WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
                    int mask = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                            | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                    c.setSystemBarsAppearance(light ? mask : 0, mask);
                }
                return;
            }
            if (Build.VERSION.SDK_INT >= 23) {
                int flags = w.getDecorView().getSystemUiVisibility();
                if (light) {
                    flags |= View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
                } else {
                    flags &= ~View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
                }
                if (Build.VERSION.SDK_INT >= 26) {
                    if (light) {
                        flags |= View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
                    } else {
                        flags &= ~View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
                    }
                }
                w.getDecorView().setSystemUiVisibility(flags);
            }
        } catch (Exception ignored) {
        }
    }

    /**
     * 仿微信的渐进式状态栏：240ms 内把状态栏 alpha 从 0f <-> 1f 平滑插值。
     * Android 11+ 走 WindowInsetsController.controlWindowInsetsAnimation，
     * 低于 Android 11 或动画被取消时回退到直接 show / hide。
     * 必须在 UI 线程调用。
     */
    private void animateStatusBar(final boolean show, final long durationMs) {
        final Window w = getWindow();
        final int gen = ++barGen;
        if (barFallback != null) {
            ui.removeCallbacks(barFallback);
            barFallback = null;
        }
        if (barSignal != null) {
            try {
                barSignal.cancel();
            } catch (Exception ignored) {
            }
            barSignal = null;
        }
        if (barShown == show) {
            return;
        }
        applyBarAppearance(true);

        if (Build.VERSION.SDK_INT < 30) {
            legacyStatusBar(show);
            return;
        }
        final WindowInsetsController c = w.getInsetsController();
        if (c == null) {
            legacyStatusBar(show);
            return;
        }
        final int top = lastStatusBarTop > 0 ? lastStatusBarTop : dp(28);
        final Insets target = Insets.of(0, top, 0, 0);
        final float from = show ? 0f : 1f;
        final float to = show ? 1f : 0f;
        final CancellationSignal signal = new CancellationSignal();
        barSignal = signal;
        final boolean[] settled = new boolean[]{false};

        // 兜底：onReady 万一没回调，超时后直接切状态，避免界面卡在半路
        barFallback = new Runnable() {
            @Override
            public void run() {
                if (gen == barGen && !settled[0]) {
                    settled[0] = true;
                    legacyStatusBar(show);
                }
            }
        };
        ui.postDelayed(barFallback, durationMs + 260L);

        try {
            c.controlWindowInsetsAnimation(
                    WindowInsets.Type.statusBars(),
                    durationMs,
                    new DecelerateInterpolator(),
                    signal,
                    new WindowInsetsAnimationControlListener() {
                        @Override
                        public void onReady(WindowInsetsAnimationController controller, int types) {
                            if (gen != barGen || settled[0]) {
                                try {
                                    controller.finish(show);
                                } catch (Exception ignored) {
                                }
                                return;
                            }
                            settled[0] = true;
                            ValueAnimator va = ValueAnimator.ofFloat(from, to);
                            va.setDuration(durationMs);
                            va.addUpdateListener(new ValueAnimator.AnimatorUpdateListener() {
                                @Override
                                public void onAnimationUpdate(ValueAnimator animation) {
                                    try {
                                        controller.setInsetsAndAlpha(
                                                target,
                                                (Float) animation.getAnimatedValue(),
                                                animation.getAnimatedFraction());
                                    } catch (Exception ignored) {
                                    }
                                }
                            });
                            va.addListener(new AnimatorListenerAdapter() {
                                @Override
                                public void onAnimationEnd(Animator animation) {
                                    try {
                                        controller.finish(show);
                                    } catch (Exception ignored) {
                                    }
                                    if (gen == barGen) {
                                        barShown = show;
                                    }
                                }
                            });
                            va.start();
                        }

                        @Override
                        public void onFinished(WindowInsetsAnimationController controller) {
                            if (gen == barGen) {
                                settled[0] = true;
                                barShown = show;
                            }
                        }

                        @Override
                        public void onCancelled(WindowInsetsAnimationController controller) {
                            if (gen == barGen && !settled[0]) {
                                settled[0] = true;
                                legacyStatusBar(show);
                            }
                        }
                    });
        } catch (Exception e) {
            if (gen == barGen && !settled[0]) {
                settled[0] = true;
                legacyStatusBar(show);
            }
        }
    }

    /** Android 10 及以下的降级：直接显示 / 隐藏状态栏，不做淡入淡出 */
    private void legacyStatusBar(final boolean show) {
        try {
            Window w = getWindow();
            barShown = show;
            if (Build.VERSION.SDK_INT >= 30) {
                WindowInsetsController c = w.getInsetsController();
                if (c != null) {
                    if (show) {
                        c.show(WindowInsets.Type.statusBars());
                    } else {
                        c.hide(WindowInsets.Type.statusBars());
                    }
                }
                return;
            }
            // 低于 Android 11 没有渐进控制，只切换图标深浅，状态栏保持透明常驻
            applyBarAppearance(show);
        } catch (Exception ignored) {
        }
    }

    /** 图片全屏预览：状态栏瞬时隐藏 / 恢复，不做 240ms Insets 动画（避免顶部胶囊/状态栏“缩一下”） */
    private void setViewerMode(final boolean on) {
        previewOpen = on;
        ui.postAtFrontOfQueue(new Runnable() {
            @Override
            public void run() {
                setStatusBarInstant(!on);
            }
        });
    }

    /** 瞬时切换状态栏：取消任何进行中的渐进动画，直接 show/hide */
    private void setStatusBarInstant(final boolean show) {
        barGen++;
        if (barFallback != null) {
            ui.removeCallbacks(barFallback);
            barFallback = null;
        }
        if (barSignal != null) {
            try {
                barSignal.cancel();
            } catch (Exception ignored) {
            }
            barSignal = null;
        }
        applyBarAppearance(true);
        legacyStatusBar(show);
    }

    // ================= 预测式返回：侧滑实时跟手 =================
    /**
     * Android 13+ 开启 enableOnBackInvokedCallback 之后，系统不会再调 onBackPressed()，
     * 必须自己注册回调。Android 14+ 用 OnBackAnimationCallback 拿实时进度，
     * Android 13 只有 onBackInvoked()，更早的版本继续走 onBackPressed()。
     */
    private void setupBackHandler() {
        if (Build.VERSION.SDK_INT >= 34) {
            OnBackAnimationCallback cb = new OnBackAnimationCallback() {
                @Override
                public void onBackStarted(BackEvent backEvent) {
                    if (!previewOpen) {
                        return;
                    }
                    evalJs("window.onNativeBackStarted && window.onNativeBackStarted();");
                }

                @Override
                public void onBackProgressed(BackEvent backEvent) {
                    if (!previewOpen) {
                        return;
                    }
                    evalJs("window.onNativeBackProgress && window.onNativeBackProgress("
                            + backEvent.getProgress() + "," + backEvent.getSwipeEdge() + ");");
                }

                @Override
                public void onBackCancelled() {
                    if (!previewOpen) {
                        return;
                    }
                    evalJs("window.onNativeBackCancelled && window.onNativeBackCancelled();");
                }

                @Override
                public void onBackInvoked() {
                    if (previewOpen) {
                        // 预览开着：交给前端从当前侧滑位置无缝飞回原气泡
                        evalJs("window.onNativeBackPressed && window.onNativeBackPressed();");
                        return;
                    }
                    handleBackFallback();
                }
            };
            backCallback = cb;
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT, cb);
        } else if (Build.VERSION.SDK_INT >= 33) {
            OnBackInvokedCallback cb = new OnBackInvokedCallback() {
                @Override
                public void onBackInvoked() {
                    handleBackFallback();
                }
            };
            backCallback = cb;
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT, cb);
        }
    }

    private void evalJs(String js) {
        if (web == null) {
            return;
        }
        try {
            web.evaluateJavascript(js, null);
        } catch (Exception ignored) {
        }
    }

    /** 普通的返回键逻辑：先让页面关浮层，主界面要 2 秒内连滑两次才退出 */
    private void handleBackFallback() {
        if (sharePanel != null && sharePanel.getVisibility() == View.VISIBLE) {
            hideSharePanel();
            return;
        }
        if (web != null && web.getVisibility() == View.VISIBLE) {
            web.evaluateJavascript(
                    "(function(){try{return window.__handleBack ? window.__handleBack() : false;}"
                            + "catch(e){return false;}})()",
                    new ValueCallback<String>() {
                        @Override
                        public void onReceiveValue(String value) {
                            if ("true".equals(value)) {
                                return;   // 页面已经自己关掉了浮层
                            }
                            long now = System.currentTimeMillis();
                            if (now - lastBackTime < 2000) {
                                // 连滑两次：退到后台，连接保持不断
                                moveTaskToBack(true);
                            } else {
                                lastBackTime = now;
                                Toast.makeText(MainActivity.this, "再滑一次退出", Toast.LENGTH_SHORT).show();
                            }
                        }
                    });
            return;
        }
        if (Build.VERSION.SDK_INT >= 33) {
            finish();
        } else {
            super.onBackPressed();
        }
    }

    /**
     * 把安全区换算成 CSS 逻辑像素注入网页。
     * 注意必须除以 density：直接塞物理像素会让顶部留白变成 3 倍。
     */
    private void pushInsets() {
        if (web == null) {
            return;
        }
        if (insetTop > 0) {
            lastStatusBarTop = insetTop;
        }
        float density = getResources().getDisplayMetrics().density;
        if (density <= 0f) {
            density = 1f;
        }
        int topCss = (int) (lastStatusBarTop / density);
        topCss = Math.max(24, Math.min(56, topCss));
        int bottomCss = (int) (insetBottom / density);
        String js = "(function(){var s=document.documentElement.style;"
                + "s.setProperty('--safe-top','" + topCss + "px');"
                + "s.setProperty('--safe-bottom','" + bottomCss + "px');})();";
        try {
            web.evaluateJavascript(js, null);
        } catch (Exception ignored) {
        }
    }

    private void requestLegacyStoragePermission() {
        if (Build.VERSION.SDK_INT >= 23 && Build.VERSION.SDK_INT <= 28) {
            try {
                if (checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE)
                        != PackageManager.PERMISSION_GRANTED) {
                    requestPermissions(new String[]{Manifest.permission.WRITE_EXTERNAL_STORAGE},
                            PERM_REQUEST);
                }
            } catch (Exception ignored) {
            }
        }
    }

    // ================= 界面 =================
    private void buildUi() {
        root = new FrameLayout(this);
        root.setBackgroundColor(0xFFEDEDED);

        // 监听系统栏内边距，实时同步给网页
        root.setOnApplyWindowInsetsListener(new View.OnApplyWindowInsetsListener() {
            @Override
            public WindowInsets onApplyWindowInsets(View v, WindowInsets insets) {
                if (Build.VERSION.SDK_INT >= 30) {
                    Insets bars = insets.getInsets(WindowInsets.Type.systemBars());
                    insetTop = bars.top;
                    insetBottom = bars.bottom;
                } else {
                    insetTop = insets.getSystemWindowInsetTop();
                    insetBottom = insets.getSystemWindowInsetBottom();
                }
                pushInsets();
                return insets;
            }
        });

        connectScreen = new LinearLayout(this);
        connectScreen.setOrientation(LinearLayout.VERTICAL);
        connectScreen.setGravity(Gravity.CENTER_HORIZONTAL);
        connectScreen.setPadding(dp(28), dp(90), dp(28), dp(28));

        TextView title = new TextView(this);
        title.setText("LinkDrop");
        title.setTextSize(24);
        title.setTextColor(0xFF111111);
        title.setGravity(Gravity.CENTER);
        connectScreen.addView(title);

        TextView sub = new TextView(this);
        sub.setText("免登录 · 不自动删除 · 局域网直传");
        sub.setTextSize(13);
        sub.setTextColor(0xFF888888);
        sub.setGravity(Gravity.CENTER);
        sub.setPadding(0, dp(8), 0, dp(32));
        connectScreen.addView(sub);

        statusText = new TextView(this);
        statusText.setText("正在搜索同一 Wi-Fi 下的电脑…");
        statusText.setTextSize(14);
        statusText.setTextColor(0xFF0B8F5A);
        statusText.setGravity(Gravity.CENTER);
        statusText.setPadding(0, 0, 0, dp(16));
        connectScreen.addView(statusText);

        Button scanBtn = new Button(this);
        scanBtn.setText("扫一扫");
        scanBtn.setTextSize(17);
        scanBtn.setTextColor(0xFFFFFFFF);
        scanBtn.setBackgroundColor(0xFF0B8F5A);
        scanBtn.setPadding(0, 0, 0, 0);
        LinearLayout.LayoutParams slp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(48));
        slp.topMargin = dp(4);
        slp.bottomMargin = dp(14);
        scanBtn.setLayoutParams(slp);
        scanBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                startQrScan();
            }
        });
        connectScreen.addView(scanBtn);

        TextView manualHint = new TextView(this);
        manualHint.setText("或输入电脑右上角二维码下方的地址");
        manualHint.setTextSize(12);
        manualHint.setTextColor(0xFF777777);
        manualHint.setGravity(Gravity.CENTER);
        manualHint.setPadding(0, 0, 0, dp(8));
        connectScreen.addView(manualHint);

        addrInput = new EditText(this);
        addrInput.setHint("电脑地址，如 192.168.1.10:8000");
        addrInput.setSingleLine(true);
        addrInput.setTextSize(16);
        addrInput.setGravity(Gravity.CENTER);
        connectScreen.addView(addrInput);

        Button btn = new Button(this);
        btn.setText("连接");
        btn.setTextSize(17);
        btn.setTextColor(0xFFFFFFFF);
        btn.setBackgroundColor(0xFF0B8F5A);
        LinearLayout.LayoutParams blp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(52));
        blp.topMargin = dp(16);
        btn.setLayoutParams(blp);
        btn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                connectManual();
            }
        });
        connectScreen.addView(btn);

        root.addView(connectScreen, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));

        web = new WebView(this);
        web.setVisibility(View.GONE);
        root.addView(web, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));

        buildSharePanel();

        configureWeb();
        setContentView(root);
    }

    // ================= 分享发送进度面板 =================
    private void buildSharePanel() {
        sharePanel = new LinearLayout(this);
        sharePanel.setOrientation(LinearLayout.VERTICAL);
        sharePanel.setGravity(Gravity.CENTER);
        sharePanel.setBackgroundColor(0x99000000);
        sharePanel.setVisibility(View.GONE);
        sharePanel.setClickable(true);   // 拦截点击，避免穿透到下面的页面

        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setGravity(Gravity.CENTER);
        card.setBackgroundColor(0xFFFFFFFF);
        card.setPadding(dp(24), dp(22), dp(24), dp(20));
        LinearLayout.LayoutParams clp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        clp.setMargins(dp(28), 0, dp(28), 0);
        card.setLayoutParams(clp);

        shareTitle = new TextView(this);
        shareTitle.setText("正在发送到电脑…");
        shareTitle.setTextSize(17);
        shareTitle.setTextColor(0xFF111111);
        card.addView(shareTitle);

        shareName = new TextView(this);
        shareName.setTextSize(13);
        shareName.setTextColor(0xFF666666);
        shareName.setPadding(0, dp(8), 0, dp(14));
        shareName.setMaxLines(2);
        card.addView(shareName);

        shareBar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        shareBar.setMax(100);
        shareBar.setProgress(0);
        card.addView(shareBar, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(6)));

        sharePercent = new TextView(this);
        sharePercent.setTextSize(13);
        sharePercent.setTextColor(0xFF0B8F5A);
        sharePercent.setPadding(0, dp(10), 0, 0);
        sharePercent.setText("准备中…");
        card.addView(sharePercent);

        shareDoneBtn = new Button(this);
        shareDoneBtn.setText("完成");
        shareDoneBtn.setTextColor(0xFFFFFFFF);
        shareDoneBtn.setBackgroundColor(0xFF0B8F5A);
        shareDoneBtn.setVisibility(View.GONE);
        LinearLayout.LayoutParams blp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(46));
        blp.topMargin = dp(18);
        shareDoneBtn.setLayoutParams(blp);
        shareDoneBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                hideSharePanel();
            }
        });
        card.addView(shareDoneBtn);

        sharePanel.addView(card);
        root.addView(sharePanel, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));
    }

    private void showSharePanel(String title, String name) {
        shareTitle.setText(title);
        shareName.setText(name);
        sharePercent.setText("准备中…");
        shareBar.setIndeterminate(false);
        shareBar.setProgress(0);
        shareDoneBtn.setVisibility(View.GONE);
        sharePanel.setVisibility(View.VISIBLE);
    }

    private void updateShare(String title, String name, long sent, long total) {
        shareTitle.setText(title);
        shareName.setText(name);
        if (total > 0) {
            int pct = (int) (sent * 100L / total);
            if (pct > 100) {
                pct = 100;
            }
            shareBar.setIndeterminate(false);
            shareBar.setProgress(pct);
            sharePercent.setText(pct + "%  ·  " + fmtSize(sent) + " / " + fmtSize(total));
        } else {
            shareBar.setIndeterminate(true);
            sharePercent.setText("已发送 " + fmtSize(sent));
        }
    }

    private void finishShare(String title, String detail) {
        shareTitle.setText(title);
        shareName.setText(detail);
        shareBar.setIndeterminate(false);
        shareBar.setProgress(100);
        sharePercent.setText("");
        shareDoneBtn.setVisibility(View.VISIBLE);
    }

    private void hideSharePanel() {
        sharePanel.setVisibility(View.GONE);
        shareBusy = false;
    }

    private String fmtSize(long b) {
        if (b < 1024) {
            return b + " B";
        }
        if (b < 1024 * 1024) {
            return String.format("%.1f KB", b / 1024.0);
        }
        if (b < 1024L * 1024 * 1024) {
            return String.format("%.1f MB", b / 1024.0 / 1024.0);
        }
        return String.format("%.2f GB", b / 1024.0 / 1024.0 / 1024.0);
    }

    private long getFileSize(Uri uri) {
        Cursor cursor = null;
        try {
            cursor = getContentResolver().query(uri, null, null, null, null);
            if (cursor != null && cursor.moveToFirst()) {
                int idx = cursor.getColumnIndex(OpenableColumns.SIZE);
                if (idx >= 0 && !cursor.isNull(idx)) {
                    return cursor.getLong(idx);
                }
            }
        } catch (Exception ignored) {
        } finally {
            if (cursor != null) {
                cursor.close();
            }
        }
        return -1;
    }

    private interface ProgressListener {
        void onProgress(long sent, long total);
    }

    private void configureWeb() {
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);   // localStorage：保存设备 ID / 设备名
        s.setAllowFileAccess(true);
        s.setAllowContentAccess(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setSupportZoom(false);
        s.setBuiltInZoomControls(false);
        s.setTextZoom(100);

        // 长按必须可用：手机输入框长按要能弹出系统原生的「粘贴 / 全选 / 复制」浮条
        web.setLongClickable(true);
        // 关闭 WebView 自带的长按触感：震动只由网页里的 haptic() 单源触发，
        // 否则系统默认触感 + 我们的震动会变成"震两下"。
        // 这只影响触感反馈，不影响长按选中文本 / 弹出粘贴浮条。
        web.setHapticFeedbackEnabled(false);
        web.setOnLongClickListener(null);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri u = request.getUrl();
                if (u == null) {
                    return false;
                }
                String host = u.getHost();
                if (host != null && host.equals(serverHost)) {
                    return false;   // 站内地址留在 App 内
                }
                try {
                    Intent i = new Intent(Intent.ACTION_VIEW, u);
                    i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    startActivity(i);
                } catch (Exception ignored) {
                }
                return true;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                super.onPageFinished(view, url);
                // 只有真的停在网页上才算连上；错误页也会走这里，所以看可见性
                if (web.getVisibility() == View.VISIBLE) {
                    pageReady = true;
                    cancelConnectWatchdog();
                }
                pushInsets();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            fallBackToManual(lastAddr,
                                    "连不上 " + hostOf(lastAddr) + "：请确认电脑端已启动，手机和电脑在同一个网络");
                        }
                    });
                }
            }
        });

        // 网页里通过 window.Android.xxx 调用原生能力
        web.addJavascriptInterface(new Bridge(), "Android");

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                             FileChooserParams params) {
                if (fileCallback != null) {
                    fileCallback.onReceiveValue(null);
                }
                fileCallback = callback;
                // 用 ACTION_OPEN_DOCUMENT 才能申请持久化读取权限，
                // 这样本机发出的文件之后可以直接秒开，不用再从电脑下载一遍。
                Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("*/*");
                intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                        | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION);
                try {
                    // 不套 createChooser：部分选择器会丢掉 persistable 标志
                    startActivityForResult(intent, FILE_REQUEST);
                    return true;
                } catch (Exception e) {
                    // 极少数机型没有文档选择器，退回普通选择器
                    try {
                        Intent legacy = new Intent(Intent.ACTION_GET_CONTENT);
                        legacy.addCategory(Intent.CATEGORY_OPENABLE);
                        legacy.setType("*/*");
                        legacy.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                        startActivityForResult(legacy, FILE_REQUEST);
                        return true;
                    } catch (Exception e2) {
                        fileCallback = null;
                        return false;
                    }
                }
            }
        });

        web.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String userAgent, String contentDisposition,
                                        String mimetype, long contentLength) {
                try {
                    Intent i = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
                    i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    startActivity(i);
                } catch (Exception e) {
                    Toast.makeText(MainActivity.this, "无法打开下载链接", Toast.LENGTH_SHORT).show();
                }
            }
        });
    }

    // ================= 连接管理 =================
    private void showConnect(boolean search) {
        web.setVisibility(View.GONE);
        connectScreen.setVisibility(View.VISIBLE);
        if (search) {
            statusText.setText("正在搜索同一 Wi-Fi 下的电脑…");
            startDiscovery();
        }
    }

    private void connectManual() {
        loadServer(addrInput.getText().toString());
    }

    private void loadServer(String addr) {
        String a = addr == null ? "" : addr.trim();
        if (a.length() == 0) {
            Toast.makeText(this, "请输入电脑地址", Toast.LENGTH_SHORT).show();
            return;
        }
        if (!a.startsWith("http://") && !a.startsWith("https://")) {
            if (!a.contains(":")) {
                a = a + ":8000";
            }
            a = "http://" + a;
        }
        Uri u = Uri.parse(a);
        if (u.getHost() == null) {
            Toast.makeText(this, "地址格式不正确", Toast.LENGTH_SHORT).show();
            return;
        }
        serverHost = u.getHost();
        prefs.edit().putString(KEY_SERVER, a).apply();
        stopDiscovery();
        connectScreen.setVisibility(View.GONE);
        web.setVisibility(View.VISIBLE);
        // 把手机端自己的设备 ID / 设备名传给页面，保证分享上传的消息显示在"自己"这一侧
        String url = a + (a.contains("?") ? "&" : "?")
                + "sid=" + Uri.encode(senderId)
                + "&dname=" + Uri.encode(deviceName());
        web.loadUrl(url);
        processPending();
        armConnectWatchdog(a);
    }

    // 看门狗：N 秒内没把网页加载出来，就认定这次连不上
    private void armConnectWatchdog(final String addr) {
        cancelConnectWatchdog();
        pageReady = false;
        final int seq = ++connectSeq;
        connectWatchdog = new Runnable() {
            @Override
            public void run() {
                if (seq != connectSeq || pageReady) {
                    return;
                }
                fallBackToManual(addr,
                        "连不上 " + hostOf(addr) + "：请确认电脑端已启动，手机和电脑在同一个网络");
            }
        };
        ui.postDelayed(connectWatchdog, 7000);
    }

    private void cancelConnectWatchdog() {
        if (connectWatchdog != null) {
            ui.removeCallbacks(connectWatchdog);
            connectWatchdog = null;
        }
    }

    /** 退回手动填地址这一屏，顺手把刚才试过的地址填进输入框，改两个数字就能重连 */
    private void fallBackToManual(String addr, String msg) {
        cancelConnectWatchdog();
        connectSeq++;           // 让在途的看门狗彻底失效
        stopDiscovery();
        web.setVisibility(View.GONE);
        connectScreen.setVisibility(View.VISIBLE);
        if (addr != null && addr.length() > 0) {
            lastAddr = addr;
            addrInput.setText(compactAddr(addr));
        }
        statusText.setTextColor(0xFFD14343);
        statusText.setText(msg == null || msg.length() == 0
                ? "连接失败，请检查地址或换个网络再试" : msg);
    }

    /** 只取 host:port，用来写提示文案 */
    private String hostOf(String addr) {
        String a = addr == null ? "" : addr.trim();
        if (a.length() == 0) {
            return "电脑";
        }
        try {
            Uri u = Uri.parse(a.startsWith("http") ? a : "http://" + a);
            String h = u.getHost();
            if (h != null && h.length() > 0) {
                int p = u.getPort();
                return p > 0 ? h + ":" + p : h + ":8000";
            }
        } catch (Exception ignored) {
        }
        return a;
    }

    /** 输入框里只显示 10.0.0.1:8000 这种紧凑形式，别塞满 http:// */
    private String compactAddr(String addr) {
        String a = addr == null ? "" : addr.trim();
        a = a.replaceFirst("(?i)^https?://", "");
        int slash = a.indexOf('/');
        if (slash > 0) {
            a = a.substring(0, slash);
        }
        int q = a.indexOf('?');
        if (q > 0) {
            a = a.substring(0, q);
        }
        return a;
    }

    // ================= 自动发现（UDP 广播） =================
    private void startDiscovery() {
        stopDiscovery();
        discovering = true;
        discoveryThread = new Thread(new Runnable() {
            @Override
            public void run() {
                DatagramSocket sock = null;
                try {
                    sock = new DatagramSocket(DISCOVERY_PORT);
                    sock.setBroadcast(true);
                    sock.setSoTimeout(4000);
                    byte[] buf = new byte[256];
                    while (discovering) {
                        DatagramPacket packet = new DatagramPacket(buf, buf.length);
                        try {
                            sock.receive(packet);
                        } catch (SocketTimeoutException e) {
                            continue;
                        }
                        String msg = new String(packet.getData(), 0, packet.getLength(), "UTF-8");
                        if (msg.startsWith("FILETRANSFER|")) {
                            String port = msg.substring("FILETRANSFER|".length()).trim();
                            String ip = packet.getAddress().getHostAddress();
                            final String addr = ip + ":" + port;
                            ui.post(new Runnable() {
                                @Override
                                public void run() {
                                    if (discovering) {
                                        addrInput.setText(addr);
                                        statusText.setText("已发现电脑：" + addr);
                                        loadServer(addr);
                                    }
                                }
                            });
                            break;
                        }
                    }
                } catch (Exception e) {
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            statusText.setText("自动搜索不可用，请手动输入电脑地址");
                        }
                    });
                } finally {
                    if (sock != null) {
                        sock.close();
                    }
                }
            }
        });
        discoveryThread.setDaemon(true);
        discoveryThread.start();
    }

    private void stopDiscovery() {
        discovering = false;
        if (discoveryThread != null) {
            discoveryThread.interrupt();
            discoveryThread = null;
        }
    }

    // ================= 接收系统分享（文件 / 文字） =================
    private void handleShareIntent(Intent intent) {
        if (intent == null) {
            return;
        }
        String action = intent.getAction();
        if (!Intent.ACTION_SEND.equals(action) && !Intent.ACTION_SEND_MULTIPLE.equals(action)) {
            return;
        }

        try {
            if (Intent.ACTION_SEND.equals(action)) {
                Uri uri = intent.getParcelableExtra(Intent.EXTRA_STREAM);
                if (uri != null) {
                    pendingUris.add(uri);
                }
            } else {
                ArrayList<Uri> uris = intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
                if (uris != null) {
                    pendingUris.addAll(uris);
                }
            }
        } catch (Exception ignored) {
        }

        String text = intent.getStringExtra(Intent.EXTRA_TEXT);
        if (text != null && text.trim().length() > 0) {
            pendingText = text;
        }

        // 消费掉，避免重复发送
        intent.removeExtra(Intent.EXTRA_STREAM);
        intent.removeExtra(Intent.EXTRA_TEXT);
    }

    private void processPending() {
        final String server = prefs.getString(KEY_SERVER, "");
        final ArrayList<Uri> uris = new ArrayList<>(pendingUris);
        final String text = pendingText;
        pendingUris.clear();
        pendingText = null;
        if (uris.isEmpty() && text == null) {
            return;
        }

        if (server == null || server.length() == 0) {
            Toast.makeText(this, "请先连接电脑，连接后再分享一次", Toast.LENGTH_LONG).show();
            showConnect(true);
            return;
        }
        if (shareBusy) {
            Toast.makeText(this, "正在发送中，请稍候", Toast.LENGTH_SHORT).show();
            return;
        }
        shareBusy = true;

        final int totalCount = uris.size() + (text != null ? 1 : 0);
        ui.post(new Runnable() {
            @Override
            public void run() {
                showSharePanel("正在发送到电脑…", "共 " + totalCount + " 项");
            }
        });

        final String[] lastError = {""};
        new Thread(new Runnable() {
            @Override
            public void run() {
                int ok = 0;
                int index = 0;
                for (final Uri uri : uris) {
                    index++;
                    final int cur = index;
                    final String name = getDisplayName(uri);
                    final long size = getFileSize(uri);
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            updateShare("正在发送 " + cur + "/" + totalCount, name, 0, size);
                        }
                    });
                    try {
                        if (uploadOne(server, uri, new ProgressListener() {
                            @Override
                            public void onProgress(final long sent, final long total) {
                                ui.post(new Runnable() {
                                    @Override
                                    public void run() {
                                        updateShare("正在发送 " + cur + "/" + totalCount,
                                                name, sent, total > 0 ? total : size);
                                    }
                                });
                            }
                        })) {
                            ok++;
                        } else {
                            lastError[0] = "服务器未返回成功状态";
                        }
                    } catch (Throwable t) {
                        // 大文件失败最常见的原因是内存不足或超时，这里把原因带出来
                        String m = t.getMessage();
                        lastError[0] = (m != null && m.length() > 0) ? m : t.getClass().getSimpleName();
                    }
                }

                boolean textOk = false;
                if (text != null) {
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            updateShare("正在发送文字", "文字消息", 0, 0);
                        }
                    });
                    try {
                        textOk = sendText(server, text);
                    } catch (Throwable t) {
                        String m = t.getMessage();
                        lastError[0] = (m != null && m.length() > 0) ? m : t.getClass().getSimpleName();
                    }
                }

                final int done = ok;
                final boolean tOk = textOk;
                final String err = lastError[0];
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        StringBuilder sb = new StringBuilder();
                        if (!uris.isEmpty()) {
                            sb.append("文件 ").append(done).append("/").append(uris.size()).append(" 个成功");
                        }
                        if (text != null) {
                            sb.append(tOk ? " · 文字已发送" : " · 文字发送失败");
                        }
                        if (err != null && err.length() > 0) {
                            sb.append("\n原因：").append(err);
                        }
                        boolean allOk = done == uris.size() && (text == null || tOk);
                        finishShare(allOk ? "发送完成 ✓" : "部分发送失败", sb.toString());
                        // 让页面重新拉一次历史，确保刚发的文件立刻出现在对话框里
                        if (web != null) {
                            web.evaluateJavascript(
                                    "window.__reloadHistory && window.__reloadHistory();", null);
                        }
                    }
                });
            }
        }).start();
    }

    private String getDisplayName(Uri uri) {
        String name = null;
        Cursor cursor = null;
        try {
            cursor = getContentResolver().query(uri, null, null, null, null);
            if (cursor != null && cursor.moveToFirst()) {
                int idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                if (idx >= 0) {
                    name = cursor.getString(idx);
                }
            }
        } catch (Exception ignored) {
        } finally {
            if (cursor != null) {
                cursor.close();
            }
        }
        if (name == null || name.length() == 0) {
            name = uri.getLastPathSegment();
        }
        if (name == null || name.length() == 0) {
            name = "shared_file";
        }
        return name;
    }

    private void writeField(OutputStream out, String boundary, String name, String value) throws Exception {
        out.write(("--" + boundary + "\r\n").getBytes("UTF-8"));
        out.write(("Content-Disposition: form-data; name=\"" + name + "\"\r\n\r\n").getBytes("UTF-8"));
        out.write(value.getBytes("UTF-8"));
        out.write("\r\n".getBytes("UTF-8"));
    }

    private boolean uploadOne(String server, Uri uri, ProgressListener listener) throws Exception {
        String boundary = "----FT" + System.currentTimeMillis();
        HttpURLConnection conn = (HttpURLConnection) new URL(server + "/api/upload").openConnection();
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setConnectTimeout(10000);
        conn.setReadTimeout(300000);
        conn.setRequestProperty("Content-Type", "multipart/form-data; boundary=" + boundary);
        // 关键：必须用流式发送。不设置的话 HttpURLConnection 会把整个请求体先攒在内存里，
        // 大文件会直接内存溢出失败，而且进度条也不会动。
        conn.setChunkedStreamingMode(256 * 1024);

        OutputStream out = conn.getOutputStream();
        String name = getDisplayName(uri);
        long size = getFileSize(uri);
        out.write(("--" + boundary + "\r\n").getBytes("UTF-8"));
        out.write(("Content-Disposition: form-data; name=\"file\"; filename=\"" + name + "\"\r\n")
                .getBytes("UTF-8"));
        out.write("Content-Type: application/octet-stream\r\n\r\n".getBytes("UTF-8"));

        InputStream in = getContentResolver().openInputStream(uri);
        if (in == null) {
            out.close();
            return false;
        }
        byte[] buf = new byte[256 * 1024];   // 流式写入，边传边报进度
        int n;
        long sent = 0;
        while ((n = in.read(buf)) > 0) {
            out.write(buf, 0, n);
            sent += n;
            if (listener != null) {
                listener.onProgress(sent, size);
            }
        }
        in.close();
        out.write("\r\n".getBytes("UTF-8"));

        writeField(out, boundary, "sender_id", senderId);
        writeField(out, boundary, "device_name", deviceName());
        out.write(("--" + boundary + "--\r\n").getBytes("UTF-8"));
        out.flush();
        out.close();

        int code = conn.getResponseCode();
        if (code != 200) {
            String detail = "";
            try {
                InputStream err = conn.getErrorStream();
                if (err != null) {
                    byte[] b = new byte[512];
                    int got = err.read(b);
                    if (got > 0) {
                        detail = new String(b, 0, got, "UTF-8").replace('\n', ' ').trim();
                    }
                    err.close();
                }
            } catch (Exception ignored) {
            }
            conn.disconnect();
            throw new Exception("服务器返回 " + code + (detail.length() > 0 ? "：" + detail : ""));
        }
        conn.disconnect();
        return true;
    }

    private boolean sendText(String server, String content) throws Exception {
        String boundary = "----FT" + System.currentTimeMillis();
        HttpURLConnection conn = (HttpURLConnection) new URL(server + "/api/text").openConnection();
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setConnectTimeout(8000);
        conn.setReadTimeout(30000);
        conn.setRequestProperty("Content-Type", "multipart/form-data; boundary=" + boundary);

        OutputStream out = conn.getOutputStream();
        writeField(out, boundary, "sender_id", senderId);
        writeField(out, boundary, "device_name", deviceName());
        writeField(out, boundary, "content", content);
        out.write(("--" + boundary + "--\r\n").getBytes("UTF-8"));
        out.flush();
        out.close();

        int code = conn.getResponseCode();
        conn.disconnect();
        return code == 200;
    }

    // ================= 网页 ↔ 原生桥 =================
    private class Bridge {

        /**
         * 收到即直存：图片 / 视频进相册，其余进 Download/LinkDrop。
         * thenOpen=true 表示这是用户点击触发的接收，下完瞬间自动拉起系统程序打开。
         */
        @JavascriptInterface
        public void receiveFile(final String msgId, final String savedName,
                                final String fileName, final String kind, final boolean thenOpen) {
            final String server = prefs.getString(KEY_SERVER, "");
            if (savedName == null || savedName.length() == 0
                    || msgId == null || msgId.length() == 0) {
                notifyRecv(msgId, false, "消息参数不完整");
                return;
            }
            final String safeSaved = new File(savedName).getName();
            final String display = safeName(fileName != null && fileName.length() > 0 ? fileName : safeSaved);
            final String mediaKind = kind == null ? "file" : kind;
            // 已接收过的文件优先直接打开，不再因重新查询 MediaStore 失败而强制重下。
            Uri existing = findPublicUri(msgId, display, mediaKind, 0L);
            if (existing != null) {
                if (thenOpen) {
                    notifyRecv(msgId, true, existing.toString());
                    openPublic(msgId, existing.toString(), display);
                } else {
                    notifyRecv(msgId, true, existing.toString());
                }
                return;
            }
            if (server == null || server.length() == 0) {
                notifyRecv(msgId, false, "未连接电脑，请检查电脑是否已打开");
                return;
            }
            // 同一个消息已在下载/排队：不再重复下载；用户这时点了它，就记下来，下完立刻打开
            if (recvActive.contains(msgId)) {
                if (thenOpen) recvWantOpen.add(msgId);
                return;
            }
            recvActive.add(msgId);
            if (thenOpen) recvWantOpen.add(msgId);
            final boolean priority = thenOpen;
            Runnable task = new Runnable() {
                @Override
                public void run() {
                    boolean ok = false;
                    Uri uri = null;
                    try {
                        uri = fetchToPublic(server, safeSaved, display, mediaKind, msgId);
                        if (uri == null) {
                            notifyRecv(msgId, false, "未获得可用文件，请重新接收");
                            return;
                        }
                        ok = true;
                        notifyRecv(msgId, true, uri.toString());
                    } catch (Exception e) {
                        notifyRecv(msgId, false, friendlyError(e));
                    } finally {
                        recvActive.remove(msgId);
                        final boolean shouldOpen = recvWantOpen.remove(msgId);
                        if (ok && uri != null && shouldOpen) {
                            final String u = uri.toString();
                            ui.post(new Runnable() {
                                @Override
                                public void run() {
                                    try {
                                        openPublic(msgId, u, display);
                                    } catch (Exception ignored) {
                                    }
                                }
                            });
                        }
                    }
                }
            };
            // 用户点击/新文件优先，历史自动接收串行排后面，绝不占满带宽
            if (priority) saveHighExec.execute(task);
            else autoRecvExec.execute(task);
        }

        /** 网页问：公共目录里这份文件是否已经存在？返回 content:// URI，没有返回空串 */
        @JavascriptInterface
        public String hasPublic(final String fileName, final String kind) {
            return hasPublic("", fileName, kind, 0L);
        }

        /** 按消息身份查已接收文件；旧版网页仍可用文件名查询（大小未知时不阻止兼容逻辑）。 */
        @JavascriptInterface
        public String hasPublic(final String msgId, final String fileName,
                                final String kind, final long size) {
            if (fileName == null || fileName.length() == 0) {
                return "";
            }
            Uri u = findPublicUri(msgId, safeName(fileName), kind == null ? "file" : kind, size);
            return u == null ? "" : u.toString();
        }

        /** 打开公共目录里已有的文件；.apk 直接拉起系统安装器 */
        @JavascriptInterface
        public void openPublic(final String msgId, final String uriStr, final String fileName) {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    MainActivity.this.openPublic(msgId, uriStr, fileName);
                }
            });
        }

        /** 打开系统文件管理器，定位到 LinkDrop 保存目录 */
        @JavascriptInterface
        public void openFileLocation(final String savedName, final String fileName, final String kind) {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    MainActivity.this.openFileLocation(fileName, kind);
                }
            });
        }

        /** 兜底重新保存：相册 / 下载目录里的原文件被误删时，从电脑再拉一份 */
        @JavascriptInterface
        public void saveFile(final String savedName, final String fileName, final String kind) {
            final String server = prefs.getString(KEY_SERVER, "");
            if (server == null || server.length() == 0 || savedName == null || savedName.length() == 0) {
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        Toast.makeText(MainActivity.this, "请先连接电脑", Toast.LENGTH_SHORT).show();
                    }
                });
                return;
            }
            final String safeSaved = new File(savedName).getName();
            final String display = safeName(fileName != null && fileName.length() > 0 ? fileName : safeSaved);
            final String mediaKind = kind == null ? "file" : kind;
            saveExec.execute(new Runnable() {
                @Override
                public void run() {
                    try {
                        Uri uri = fetchToPublic(server, safeSaved, display, mediaKind, "");
                        final boolean ok = uri != null;
                        ui.post(new Runnable() {
                            @Override
                            public void run() {
                                Toast.makeText(MainActivity.this,
                                        ok ? "已重新保存：" + display : "保存失败",
                                        Toast.LENGTH_LONG).show();
                            }
                        });
                    } catch (Exception e) {
                        ui.post(new Runnable() {
                            @Override
                            public void run() {
                                Toast.makeText(MainActivity.this, "保存失败", Toast.LENGTH_LONG).show();
                            }
                        });
                    }
                }
            });
        }

        /** 在网页里改了设备名：同步给原生，分享上传时也用这个名字 */
        @JavascriptInterface
        public void setDeviceName(final String name) {
            if (name == null || name.trim().length() == 0) {
                return;
            }
            prefs.edit().putString(KEY_DEVICE_NAME, name.trim()).apply();
        }

        /** 图片全屏预览：同一帧触发状态栏 240ms 淡出 / 淡入 */
        @JavascriptInterface
        public void setViewerMode(final boolean on) {
            MainActivity.this.setViewerMode(on);
        }

        /** 上传完成：把 msg_id 绑到用户选中的原始文件上，之后点击可以秒开 */
        @JavascriptInterface
        public boolean bindLocalFile(final String msgId, final String fileName, final long size) {
            return MainActivity.this.bindLocalFile(msgId, fileName, size);
        }

        /**
         * 点击文件卡片的三级打开优先级。
         * 返回 "local"（本机原文件）/ "public"（公共目录已接收）/ "download"（需要兜底下载）。
         * 前两级直接秒开，绝不出进度条。
         */
        @JavascriptInterface
        public String openFile(final String msgId, final String savedName,
                               final String fileName, final String kind) {
            return openFile(msgId, savedName, fileName, kind, 0L);
        }

        @JavascriptInterface
        public String openFile(final String msgId, final String savedName,
                               final String fileName, final String kind, final long size) {
            final String display = safeName(fileName != null && fileName.length() > 0
                    ? fileName : "file");
            // 第一级：本机自己发出的原文件
            Uri local = readableLocalUri(msgId);
            if (local != null) {
                openUri(local, display, localMime(msgId));
                return "local";
            }
            // 第二级：公共目录里已经接收好的那一份
            long expectedSize = size > 0 ? size : sizeOfLocalMessage(msgId);
            Uri pub = findPublicUri(msgId, display, kind == null ? "file" : kind, expectedSize);
            if (pub == null) {
                // 老版本/其他下载器保存的文件可能没有 msgId 映射，回退到普通文件名查询。
                pub = findPublicUri(display, kind == null ? "file" : kind);
            }
            if (pub != null) {
                openUri(pub, display, "");
                return "public";
            }
            // v1.7.2: Java 节点已下载但还没导出到公共目录时，这里补一次导出，点击立即可开
            File nodeLocal = AndroidNodeRuntime.get(MainActivity.this).localFileFor(savedName);
            if (nodeLocal != null && nodeLocal.isFile()) {
                Uri exported = AndroidNodeRuntime.get(MainActivity.this).exportToPublic(
                        msgId, nodeLocal, display, kind == null ? "file" : kind, expectedSize);
                if (exported != null) {
                    openUri(exported, display, "");
                    return "public";
                }
            }
            // 第三级：原文件没了 / 权限失效 / 大文件未接收，交给网页请求原生队列
            return "download";
        }

        /** 用户点击尚未就绪的文件：交给 Java 节点单一原生队列下载，完成后再自动打开。 */
        @JavascriptInterface
        public String requestFile(final String msgId, final String savedName,
                                  final String fileName, final String kind, final long size) {
            try {
                return AndroidNodeRuntime.get(MainActivity.this).requestFile(msgId, savedName, size);
            } catch (Exception e) {
                return "failed";
            }
        }

        /** 长按看图时的一次轻微震动 */
        @JavascriptInterface
        public void haptic() {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    try {
                        Vibrator v = (Vibrator) getSystemService(Context.VIBRATOR_SERVICE);
                        if (v == null) {
                            return;
                        }
                        if (Build.VERSION.SDK_INT >= 26) {
                            v.vibrate(VibrationEffect.createOneShot(
                                    18L, VibrationEffect.DEFAULT_AMPLITUDE));
                        } else {
                            v.vibrate(18L);
                        }
                    } catch (Exception ignored) {
                    }
                }
            });
        }

        /** 网页顶栏的扫码按钮：手机端点它就是「扫一扫」，直接调起摄像头 */
        @JavascriptInterface
        public void scanQRCode() {
            ui.post(new Runnable() {
                @Override
                public void run() {
                    startQrScan();
                }
            });
        }

        /** 看图长按菜单里的「保存到相册」：兜底重新写一份进系统相册 */
        @JavascriptInterface
        public void saveToAlbum(final String savedName, final String fileName) {
            final String server = prefs.getString(KEY_SERVER, "");
            if (server == null || server.length() == 0
                    || savedName == null || savedName.length() == 0) {
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        Toast.makeText(MainActivity.this, "请先连接电脑", Toast.LENGTH_SHORT).show();
                    }
                });
                return;
            }
            final String safeSaved = new File(savedName).getName();
            final String display = safeName(fileName != null && fileName.length() > 0 ? fileName : safeSaved);
            saveExec.execute(new Runnable() {
                @Override
                public void run() {
                    boolean ok = false;
                    try {
                        ok = fetchToPublic(server, safeSaved, display, "image", "") != null;
                    } catch (Exception ignored) {
                    }
                    final boolean done = ok;
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            Toast.makeText(MainActivity.this,
                                    done ? "已保存到相册" : "保存失败",
                                    Toast.LENGTH_SHORT).show();
                        }
                    });
                }
            });
        }

        /**
         * 转发：把选中的文字 / 文件交给系统原生分享面板（微信、QQ 等）。
         * 文件一律用公共目录里那一份的 content:// URI，不再复制进缓存。
         */
        @JavascriptInterface
        public void share(final String json) {
            final String server = prefs.getString(KEY_SERVER, "");
            saveExec.execute(new Runnable() {
                @Override
                public void run() {
                    try {
                        JSONArray arr = new JSONArray(json);
                        ArrayList<Uri> uris = new ArrayList<>();
                        StringBuilder text = new StringBuilder();
                        for (int i = 0; i < arr.length(); i++) {
                            JSONObject o = arr.getJSONObject(i);
                            String type = o.optString("type", "");
                            String saved = o.optString("saved_name", "");
                            String name = o.optString("filename", "");
                            if ("text".equals(type)) {
                                String c = o.optString("content", "");
                                if (c.length() > 0) {
                                    if (text.length() > 0) {
                                        text.append('\n');
                                    }
                                    text.append(c);
                                }
                                continue;
                            }
                            if (saved.length() == 0) {
                                continue;
                            }
                            String display = safeName(name.length() > 0 ? name : new File(saved).getName());
                            String kind = kindOf(display, type);
                            String msgId = o.optString("id", "");
                            long size = o.optLong("size", 0L);
                            Uri u = findPublicUri(msgId, display, kind, size);
                            if (u == null) {
                                u = fetchToPublic(server, new File(saved).getName(), display, kind, msgId);
                            }
                            if (u != null) {
                                uris.add(u);
                            }
                        }
                        final ArrayList<Uri> finalUris = uris;
                        final String finalText = text.toString();
                        ui.post(new Runnable() {
                            @Override
                            public void run() {
                                startShare(finalUris, finalText);
                            }
                        });
                    } catch (final Exception e) {
                        ui.post(new Runnable() {
                            @Override
                            public void run() {
                                Toast.makeText(MainActivity.this, "转发失败：" + e.getMessage(),
                                        Toast.LENGTH_SHORT).show();
                            }
                        });
                    }
                }
            });
        }

        /** 本机内置节点 HTTP 端口（数字字符串） */
        @JavascriptInterface
        public String getNodePort() {
            return String.valueOf(AndroidNodeRuntime.get(MainActivity.this).getPort());
        }

        /**
         * 扫码入圈：解析设备圈邀请 JSON / LDGROUP| 或带 ticket 链接，保存 group_key 并立即与邀请方对账。
         * 返回 "ok" 表示成功，否则返回中文原因；绝不切换 WebView 去连对方机器。
         */
        @JavascriptInterface
        public String joinGroupByQr(final String jsonText) {
            final String res = AndroidNodeRuntime.get(MainActivity.this).joinByInviteText(jsonText);
            ui.post(new Runnable() {
                @Override
                public void run() {
                    if ("ok".equals(res)) {
                        evalJs("window.__reloadHistory && window.__reloadHistory();");
                        evalJs("window.onGroupJoined && window.onGroupJoined(true)");
                    } else if (web != null && web.getVisibility() == View.VISIBLE) {
                        evalJs("window.onGroupJoined && window.onGroupJoined(false, " + JSONObject.quote(res) + ")");
                    }
                }
            });
            return res;
        }

        /** 本机设备圈信息（邀请 JSON、6位配对码、在线数等），供邀请面板展示 */
        @JavascriptInterface
        public String getGroupInfo() {
            try {
                return AndroidNodeRuntime.get(MainActivity.this).getGroupInfoJson();
            } catch (Exception e) {
                return "{}";
            }
        }

        /** 更换本机所在设备圈密钥（旧密钥立即失效），返回新密钥 */
        @JavascriptInterface
        public String rotateGroupKey() {
            try {
                String newGk = AndroidNodeRuntime.get(MainActivity.this).getEngine().rotateGroupKey();
                evalJs("window.__reloadHistory && window.__reloadHistory();");
                return newGk;
            } catch (Exception e) {
                return "";
            }
        }
    }

    // ================= 公共目录直存 =================
    private String kindOf(String displayName, String msgType) {
        if ("image".equals(msgType)) {
            return "image";
        }
        String mime = guessMime(displayName);
        if (mime.startsWith("video/")) {
            return "video";
        }
        return "file";
    }

    private String relativePathFor(String kind) {
        if ("image".equals(kind) || "video".equals(kind)) {
            return Environment.DIRECTORY_PICTURES + "/" + DIR_NAME;
        }
        return Environment.DIRECTORY_DOWNLOADS + "/" + DIR_NAME;
    }

    private Uri collectionFor(String kind) {
        if ("image".equals(kind)) {
            return MediaStore.Images.Media.EXTERNAL_CONTENT_URI;
        }
        if ("video".equals(kind)) {
            return MediaStore.Video.Media.EXTERNAL_CONTENT_URI;
        }
        return MediaStore.Downloads.EXTERNAL_CONTENT_URI;
    }

    /** 优先按 msgId 找实际接收 URI；没有映射时仅允许「文件名 + 大小」精确匹配。 */
    private Uri findPublicUri(String msgId, String displayName, String kind, long expectedSize) {
        Uri mapped = receivedUri(msgId, expectedSize);
        if (mapped != null) {
            return mapped;
        }
        return findPublicUri(displayName, kind, expectedSize);
    }

    private Uri findPublicUri(String displayName, String kind) {
        return findPublicUri(displayName, kind, 0L);
    }

    private Uri findPublicUri(String displayName, String kind, long expectedSize) {
        if (expectedSize <= 0) {
            // 点击打开时优先使用上一次成功接收的实际 URI；不强制重新读文件大小。
            Uri existing = receivedUri(displayName, kind);
            if (existing != null) return existing;
        }
        if (displayName == null || displayName.length() == 0) {
            return null;
        }
        if (Build.VERSION.SDK_INT >= 29) {
            Uri base = collectionFor(kind);
            String rel = relativePathFor(kind) + "/";
            Cursor c = null;
            try {
                c = getContentResolver().query(base,
                        new String[]{MediaStore.MediaColumns._ID, MediaStore.MediaColumns.SIZE,
                                MediaStore.MediaColumns.IS_PENDING},
                        MediaStore.MediaColumns.DISPLAY_NAME + "=? AND "
                                + MediaStore.MediaColumns.RELATIVE_PATH + " LIKE ?",
                        new String[]{displayName, rel + "%"}, null);
                if (c != null && c.moveToFirst()) {
                    if (c.getLong(2) != 0) {
                        return null;
                    }
                    if (expectedSize > 0 && c.getLong(1) != expectedSize) {
                        return null;
                    }
                    return Uri.withAppendedPath(base, String.valueOf(c.getLong(0)));
                }
            } catch (Exception ignored) {
            } finally {
                if (c != null) {
                    c.close();
                }
            }
            return null;
        }
        File dir = new File(Environment.getExternalStoragePublicDirectory(
                ("image".equals(kind) || "video".equals(kind))
                        ? Environment.DIRECTORY_PICTURES : Environment.DIRECTORY_DOWNLOADS),
                DIR_NAME);
        File f = new File(dir, displayName);
        if (f.exists() && f.length() > 0 && (expectedSize <= 0 || f.length() == expectedSize)) {
            return DownloadProvider.uriFor(f);
        }
        return null;
    }

    /** 从电脑端拉取并以原文件名直存到系统公共目录，返回 content:// URI */
    private Uri fetchToPublic(String server, String savedName, String displayName,
                              String kind, String msgId) throws Exception {
        if (server == null || server.length() == 0) {
            return null;
        }
        HttpURLConnection conn = null;
        InputStream in = null;
        OutputStream os = null;
        Uri target = null;
        File legacyOut = null;
        File legacyTemp = null;
        boolean completed = false;
        try {
            conn = (HttpURLConnection) new URL(server + "/files/" + Uri.encode(savedName)).openConnection();
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(300000);
            if (conn.getResponseCode() != 200) {
                throw new Exception("HTTP " + conn.getResponseCode());
            }
            final long total = conn.getContentLength();
            in = conn.getInputStream();
            String mime = guessMime(displayName);

            if (Build.VERSION.SDK_INT >= 29) {
                ContentValues cv = new ContentValues();
                cv.put(MediaStore.MediaColumns.DISPLAY_NAME, displayName);
                cv.put(MediaStore.MediaColumns.MIME_TYPE, mime);
                cv.put(MediaStore.MediaColumns.RELATIVE_PATH, relativePathFor(kind));
                cv.put(MediaStore.MediaColumns.IS_PENDING, 1);
                target = getContentResolver().insert(collectionFor(kind), cv);
                if (target == null) {
                    throw new Exception("无法创建文件");
                }
                os = getContentResolver().openOutputStream(target);
                if (os == null) {
                    throw new Exception("无法写入");
                }
                pump(in, os, total, msgId);
                os.close();
                os = null;
                cv.clear();
                cv.put(MediaStore.MediaColumns.IS_PENDING, 0);
                if (getContentResolver().update(target, cv, null, null) <= 0) {
                    throw new Exception("无法发布文件");
                }
            } else {
                File dir = new File(Environment.getExternalStoragePublicDirectory(
                        ("image".equals(kind) || "video".equals(kind))
                                ? Environment.DIRECTORY_PICTURES : Environment.DIRECTORY_DOWNLOADS),
                        DIR_NAME);
                if (!dir.exists()) {
                    //noinspection ResultOfMethodCallIgnored
                    dir.mkdirs();
                }
                legacyOut = new File(dir, displayName);
                legacyTemp = new File(dir, displayName + ".part");
                if (legacyTemp.exists() && !legacyTemp.delete()) {
                    throw new Exception("无法清理旧临时文件");
                }
                os = new FileOutputStream(legacyTemp);
                pump(in, os, total, msgId);
                os.close();
                os = null;
                if (!legacyTemp.renameTo(legacyOut)) {
                    throw new Exception("无法发布文件");
                }
                MediaScannerConnection.scanFile(this,
                        new String[]{legacyOut.getAbsolutePath()}, new String[]{mime}, null);
                target = DownloadProvider.uriFor(legacyOut);
            }
            completed = true;
            rememberReceived(msgId, target, total, displayName, kind);
            return target;
        } finally {
            try { if (in != null) in.close(); } catch (Exception ignored) {}
            try { if (os != null) os.close(); } catch (Exception ignored) {}
            if (!completed) {
                if (target != null && Build.VERSION.SDK_INT >= 29) {
                    try { getContentResolver().delete(target, null, null); } catch (Exception ignored) {}
                }
                if (legacyTemp != null && legacyTemp.exists()) {
                    //noinspection ResultOfMethodCallIgnored
                    legacyTemp.delete();
                }
            }
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    /** 持久化 msgId → 实际 content URI；MediaStore 自动改名也不会把同名消息混起来。 */
    private void rememberReceived(String msgId, Uri uri, long size, String displayName, String kind) {
        if (msgId == null || msgId.length() == 0 || uri == null) return;
        try {
            JSONObject map = new JSONObject(prefs.getString(KEY_RECEIVED_MAP, "{}"));
            JSONObject item = new JSONObject();
            item.put("uri", uri.toString());
            item.put("size", size);
            item.put("name", displayName == null ? "" : displayName);
            item.put("kind", kind == null ? "file" : kind);
            map.put(msgId, item);
            prefs.edit().putString(KEY_RECEIVED_MAP, map.toString()).apply();
        } catch (Exception ignored) {}
    }

    private Uri receivedUri(String displayName, String kind) {
        try {
            JSONObject map = new JSONObject(prefs.getString(KEY_RECEIVED_MAP, "{}"));
            java.util.Iterator<String> keys = map.keys();
            String found = "";
            while (keys.hasNext()) {
                JSONObject item = map.optJSONObject(keys.next());
                if (item != null && displayName.equals(item.optString("name", ""))
                        && (kind == null || kind.equals(item.optString("kind", "file")))) {
                    found = item.optString("uri", "");
                }
            }
            if (found.length() == 0) return null;
            Uri uri = Uri.parse(found);
            // 厂商 MediaStore 行信息可能不完整，只要 URI 是本次成功接收的，就允许系统打开器尝试。
            return uri;
        } catch (Exception e) {
            return null;
        }
    }

    private Uri receivedUri(String msgId, long expectedSize) {
        if (msgId == null || msgId.length() == 0) return null;
        try {
            JSONObject map = new JSONObject(prefs.getString(KEY_RECEIVED_MAP, "{}"));
            JSONObject item = map.optJSONObject(msgId);
            if (item == null) return null;
            long savedSize = item.optLong("size", 0L);
            if (expectedSize > 0 && savedSize > 0 && savedSize != expectedSize) return null;
            Uri uri = Uri.parse(item.optString("uri", ""));
            // 仅探测 URI 是否存在，不让部分厂商不完整的 openAssetFileDescriptor 实现阻塞系统打开。
            try {
                AssetFileDescriptor afd = getContentResolver().openAssetFileDescriptor(uri, "r");
                if (afd != null) {
                    long actual = afd.getLength();
                    afd.close();
                    if (expectedSize > 0 && actual > 0 && actual != expectedSize) return null;
                }
            } catch (SecurityException e) {
                return null;
            } catch (Exception ignored) {
                // 读取探测失败时仍尝试系统打开，避免“本地存在却永远重下”。
            }
            return uri;
        } catch (Exception e) {
            return null;
        }
    }

    private long sizeOfLocalMessage(String msgId) {
        try {
            JSONObject map = new JSONObject(prefs.getString(KEY_LOCAL_MAP, "{}"));
            JSONObject item = map.optJSONObject(msgId);
            return item == null ? 0L : item.optLong("size", 0L);
        } catch (Exception e) {
            return 0L;
        }
    }

    private void pump(InputStream in, OutputStream out, long total, String msgId) throws Exception {
        byte[] buf = new byte[256 * 1024];
        int n;
        long got = 0;
        int lastPct = -1;
        while ((n = in.read(buf)) > 0) {
            out.write(buf, 0, n);
            got += n;
            if (total > 0 && msgId != null && msgId.length() > 0) {
                int pct = (int) (got * 100L / total);
                if (pct != lastPct && pct % 5 == 0) {
                    lastPct = pct;
                    notifyProgress(msgId, pct);
                }
            }
        }
        out.flush();
    }

    private void notifyProgress(final String msgId, final int pct) {
        ui.post(new Runnable() {
            @Override
            public void run() {
                if (web != null) {
                    web.evaluateJavascript(
                            "window.__onRecvProgress && window.__onRecvProgress('" + msgId + "'," + pct + ");",
                            null);
                }
            }
        });
    }

    private String friendlyError(Exception e) {
        if (e == null) return "打开失败，请重试";
        String msg = e.getMessage();
        if (e instanceof java.net.UnknownHostException || e instanceof java.net.ConnectException) {
            return "连不上电脑，请检查电脑是否已打开并在同一 Wi-Fi";
        }
        if (e instanceof java.net.SocketTimeoutException) {
            return "连接电脑超时，请检查网络后重试";
        }
        if (e instanceof SecurityException) {
            return "文件读取权限已失效，请重新接收";
        }
        return (msg == null || msg.length() == 0) ? e.getClass().getSimpleName() : msg;
    }

    private void notifyRecv(final String msgId, final boolean ok, final String uri) {
        if (msgId == null || msgId.length() == 0) {
            return;
        }
        ui.post(new Runnable() {
            @Override
            public void run() {
                if (web != null) {
                    String data = JSONObject.quote(uri == null ? "" : uri);
                    web.evaluateJavascript(
                            "window.__onRecvDone && window.__onRecvDone(" + JSONObject.quote(msgId) + ","
                                    + ok + "," + data + ");", null);
                }
            }
        });
    }

    // ================= 打开 / 安装 / 分享 =================
    private void openPublic(String msgId, String uriStr, String fileName) {
        try {
            if (uriStr == null || uriStr.length() == 0) {
                Toast.makeText(this, "文件尚未接收", Toast.LENGTH_SHORT).show();
                return;
            }
            Uri uri = Uri.parse(uriStr);
            String name = safeName(fileName != null && fileName.length() > 0 ? fileName : "file");
            String mime = guessMime(name);
            if ("application/vnd.android.package-archive".equals(mime)) {
                launchInstaller(uri, name);
                return;
            }
            Intent intent = new Intent(Intent.ACTION_VIEW);
            intent.setDataAndType(uri, mime);
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            try {
                startActivity(intent);
            } catch (Exception e) {
                Intent chooser = Intent.createChooser(intent, "选择打开方式");
                chooser.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(chooser);
            }
        } catch (Exception e) {
            Toast.makeText(this, "无法打开文件", Toast.LENGTH_SHORT).show();
        }
    }

    /** 打开系统文件管理器，定位到 LinkDrop 保存目录（Download/LinkDrop 或 Pictures/LinkDrop） */
    private void openFileLocation(String fileName, String kind) {
        boolean media = "image".equals(kind) || "video".equals(kind);
        String rel = (media ? Environment.DIRECTORY_PICTURES : Environment.DIRECTORY_DOWNLOADS) + "/" + DIR_NAME;
        Uri dirUri = android.provider.DocumentsContract.buildDocumentUri(
                "com.android.externalstorage.documents", "primary:" + rel);
        // ① 标准文件管理器精确目录（不附 GRANT 权限，避免系统 Provider URI 触发 SecurityException）
        Intent l1 = new Intent(Intent.ACTION_VIEW);
        l1.setDataAndType(dirUri, "vnd.android.document/directory");
        if (Build.VERSION.SDK_INT >= 26) l1.putExtra("android.provider.extra.INITIAL_URI", dirUri);
        if (tryStart(l1)) return;
        // ② 按类型走系统原生视图（国产 ROM 命中率最高，且能直接在列表里操作文件）
        if (media) {
            Intent gallery = new Intent(Intent.ACTION_VIEW);
            gallery.setDataAndType(android.provider.MediaStore.Images.Media.EXTERNAL_CONTENT_URI, "vnd.android.cursor.dir/image");
            if (tryStart(gallery)) return;
            Intent galleryPlain = new Intent(Intent.ACTION_VIEW, android.provider.MediaStore.Images.Media.EXTERNAL_CONTENT_URI);
            if (tryStart(galleryPlain)) return;
        } else {
            Intent downloads = new Intent(android.app.DownloadManager.ACTION_VIEW_DOWNLOADS);
            if (tryStart(downloads)) return;
            if (Build.VERSION.SDK_INT >= 29) {
                Intent mediaDownloads = new Intent(Intent.ACTION_VIEW);
                mediaDownloads.setDataAndType(android.provider.MediaStore.Downloads.EXTERNAL_CONTENT_URI, "vnd.android.cursor.dir/downloads");
                if (tryStart(mediaDownloads)) return;
            }
        }
        // ③ 内部存储根目录
        Uri rootUri = android.provider.DocumentsContract.buildRootUri("com.android.externalstorage.documents", "primary");
        if (tryStart(new Intent(Intent.ACTION_VIEW, rootUri))) return;
        // ④ SAF 目录树精确跳转（CTS 必测项，国产 ROM 基本保留，可直接定位子目录）
        Intent tree = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
        if (Build.VERSION.SDK_INT >= 26) tree.putExtra("android.provider.extra.INITIAL_URI", dirUri);
        if (tryStart(tree)) return;
        // ⑤ 系统文件管理器首页（CATEGORY_APP_FILES）
        if (Build.VERSION.SDK_INT >= 29) {
            try {
                Intent appFiles = Intent.makeMainSelectorActivity(Intent.ACTION_MAIN, Intent.CATEGORY_APP_FILES);
                if (tryStart(appFiles)) return;
            } catch (Exception ignored) {
            }
        }
        // ⑥ 国产 ROM 文件管理器包名兜底
        String[] pkgs = new String[]{
                "com.android.fileexplorer", "com.mi.android.globalFileexplorer",
                "com.huawei.filemanager", "com.hihonor.filemanager",
                "com.coloros.filemanager", "com.oneplus.filemanager",
                "com.android.filemanager", "com.iqoo.filemanager",
                "com.sec.android.app.myfiles", "com.google.android.apps.nbu.files"
        };
        for (String pkg : pkgs) {
            try {
                Intent li = getPackageManager().getLaunchIntentForPackage(pkg);
                if (li != null && tryStart(li)) {
                    Toast.makeText(this, "已打开文件管理，请进入：内部存储/" + rel, Toast.LENGTH_LONG).show();
                    return;
                }
            } catch (Exception ignored) {
            }
        }
        // ⑦ 全失败：提示实际路径
        Toast.makeText(this, "无法自动跳转，请打开文件管理查看：内部存储/" + rel, Toast.LENGTH_LONG).show();
    }

    /** 尝试启动 Intent，任何异常都返回 false 便于降级 */
    private boolean tryStart(Intent intent) {
        try {
            startActivity(intent);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    /**
     * 点 apk 的统一入口：直接把安装包喂给系统安装会话，
     * 由系统弹出它自己的安装界面（真机上那个「是否安装该应用」的官方页面）。
     * 不再用 ACTION_VIEW 去猜哪个 App 能打开 apk，从根上避免「没有找到系统安装程序」。
     */
    private void launchInstaller(final Uri uri, final String displayName) {
        if (uri == null) {
            return;
        }
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                if (Build.VERSION.SDK_INT >= 26 && !getPackageManager().canRequestPackageInstalls()) {
                    pendingInstallUri = uri;
                    pendingInstallName = displayName;
                    Toast.makeText(MainActivity.this, "请允许「安装未知应用」，返回后自动继续安装", Toast.LENGTH_LONG).show();
                    openUnknownAppSourcesSettings();
                    return;
                }
                pendingInstallUri = null;
                installViaPackageInstaller(uri, displayName);
            }
        });
    }

    /** 跳到「安装未知应用」授权页；带 package 的入口打不开就退到总列表 */
    private void openUnknownAppSourcesSettings() {
        if (Build.VERSION.SDK_INT < 26) {
            return;
        }
        try {
            Intent s = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:" + getPackageName()));
            s.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(s);
        } catch (Exception e) {
            Log.w(TAG_INSTALL, "带 package 跳未知来源设置失败: " + e.getClass().getName(), e);
            try {
                Intent s = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES);
                s.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(s);
            } catch (Exception e2) {
                Log.e(TAG_INSTALL, "跳未知来源设置彻底失败", e2);
                Toast.makeText(this, "请到系统设置-安全-安装外部来源应用中允许本应用", Toast.LENGTH_LONG).show();
            }
        }
    }

    /**
     * 主路径：系统安装会话。
     * 本应用自己 openInputStream 读字节、写进 session，全程不把 content:// 交给别人，
     * 因此不需要跨进程 Uri 授权，也不受国产 ROM 是否注册 ACTION_VIEW 的影响。
     */
    private void installViaPackageInstaller(final Uri uri, final String displayName) {
        if (!installWriting.compareAndSet(false, true)) {
            Toast.makeText(this, "正在准备安装包，请稍候…", Toast.LENGTH_SHORT).show();
            return;
        }
        installExecutor.execute(new Runnable() {
            @Override
            public void run() {
                final PackageInstaller installer = getPackageManager().getPackageInstaller();
                PackageInstaller.Session session = null;
                int sessionId = -1;
                boolean committed = false;
                Exception failure = null;
                try {
                    abandonStaleSessions(installer);

                    long sizeBytes = queryUriSize(uri);
                    Log.i(TAG_INSTALL, "准备写入安装会话 uri=" + uri + " size=" + sizeBytes);

                    PackageInstaller.SessionParams params =
                            new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
                    if (sizeBytes > 0) {
                        params.setSize(sizeBytes);
                    }
                    if (Build.VERSION.SDK_INT >= 31) {
                        params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_REQUIRED);
                    }
                    if (Build.VERSION.SDK_INT >= 33) {
                        params.setPackageSource(PackageInstaller.PACKAGE_SOURCE_LOCAL_FILE);
                    }

                    sessionId = installer.createSession(params);
                    activeInstallSessionId = sessionId;
                    session = installer.openSession(sessionId);

                    InputStream in = null;
                    OutputStream out = null;
                    long written = 0L;
                    try {
                        in = getContentResolver().openInputStream(uri);
                        if (in == null) {
                            throw new IOException("openInputStream 返回 null: " + uri);
                        }
                        out = session.openWrite("base.apk", 0, sizeBytes > 0 ? sizeBytes : -1);
                        byte[] buf = new byte[64 * 1024];
                        int n;
                        while ((n = in.read(buf)) != -1) {
                            out.write(buf, 0, n);
                            written += n;
                        }
                        if (written == 0L) {
                            throw new IOException("安装包读出来是 0 字节: " + uri);
                        }
                        session.fsync(out);
                    } finally {
                        if (out != null) {
                            try { out.close(); } catch (IOException ignored) {}
                        }
                        if (in != null) {
                            try { in.close(); } catch (IOException ignored) {}
                        }
                    }
                    Log.i(TAG_INSTALL, "写入完成 sessionId=" + sessionId + " bytes=" + written);

                    // Android 14 要求 FLAG_MUTABLE 必须配显式组件，所以这里明确指向自己
                    Intent cb = new Intent(MainActivity.this, MainActivity.class);
                    cb.setAction(ACTION_INSTALL_COMMIT);
                    cb.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
                    int piFlags = PendingIntent.FLAG_UPDATE_CURRENT;
                    if (Build.VERSION.SDK_INT >= 31) {
                        piFlags |= PendingIntent.FLAG_MUTABLE;
                    }
                    PendingIntent pi = PendingIntent.getActivity(MainActivity.this, sessionId, cb, piFlags);
                    IntentSender sender = pi.getIntentSender();
                    session.commit(sender);
                    committed = true;
                    Log.i(TAG_INSTALL, "已提交安装会话 sessionId=" + sessionId);
                } catch (Exception e) {
                    failure = e;
                    Log.e(TAG_INSTALL, "安装会话失败: " + e.getClass().getName() + ": " + e.getMessage(), e);
                    if (!committed) {
                        if (session != null) {
                            try { session.abandon(); } catch (Exception ignored) {}
                        }
                        if (sessionId != -1) {
                            try { installer.abandonSession(sessionId); } catch (Exception ignored) {}
                        }
                        if (activeInstallSessionId == sessionId) {
                            activeInstallSessionId = -1;
                        }
                    }
                } finally {
                    if (session != null) {
                        try { session.close(); } catch (Exception ignored) {}
                    }
                    installWriting.set(false);
                }

                if (failure != null) {
                    final Exception err = failure;
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            fallbackLaunchInstallerIntent(uri, displayName, err);
                        }
                    });
                }
            }
        });
    }

    /** 装之前先清掉上次没走完的会话，避免复用冲突或会话数超限 */
    private void abandonStaleSessions(PackageInstaller installer) {
        int prev = activeInstallSessionId;
        if (prev != -1) {
            try {
                installer.abandonSession(prev);
            } catch (Exception ignored) {
            }
            activeInstallSessionId = -1;
        }
        try {
            List<PackageInstaller.SessionInfo> mine = installer.getMySessions();
            if (mine != null) {
                for (int i = 0; i < mine.size(); i++) {
                    PackageInstaller.SessionInfo info = mine.get(i);
                    if (info == null) {
                        continue;
                    }
                    try {
                        installer.abandonSession(info.getSessionId());
                    } catch (Exception ignored) {
                    }
                }
            }
        } catch (Exception e) {
            Log.w(TAG_INSTALL, "枚举历史会话异常: " + e.getMessage());
        }
    }

    /** 取安装包字节数，拿不到就返回 -1（系统允许未知长度） */
    private long queryUriSize(Uri uri) {
        if (ContentResolver.SCHEME_FILE.equals(uri.getScheme())) {
            String path = uri.getPath();
            if (path != null) {
                long len = new File(path).length();
                if (len > 0) {
                    return len;
                }
            }
        }
        Cursor c = null;
        try {
            c = getContentResolver().query(uri, new String[]{OpenableColumns.SIZE}, null, null, null);
            if (c != null && c.moveToFirst()) {
                int idx = c.getColumnIndex(OpenableColumns.SIZE);
                if (idx >= 0 && !c.isNull(idx)) {
                    long len = c.getLong(idx);
                    if (len > 0) {
                        return len;
                    }
                }
            }
        } catch (Exception ignored) {
        } finally {
            if (c != null) {
                try { c.close(); } catch (Exception ignored) {}
            }
        }
        AssetFileDescriptor afd = null;
        try {
            afd = getContentResolver().openAssetFileDescriptor(uri, "r");
            if (afd != null && afd.getLength() > 0) {
                return afd.getLength();
            }
        } catch (Exception ignored) {
        } finally {
            if (afd != null) {
                try { afd.close(); } catch (IOException ignored) {}
            }
        }
        return -1L;
    }

    /** 系统安装器的回调：PENDING_USER_ACTION 时把系统确认页拉起来 */
    @SuppressWarnings("deprecation")
    private void handleInstallResultIntent(Intent intent) {
        if (intent == null || !ACTION_INSTALL_COMMIT.equals(intent.getAction())) {
            return;
        }
        intent.setAction(null);

        int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, -999);
        int sessionId = intent.getIntExtra(PackageInstaller.EXTRA_SESSION_ID, -1);
        String msg = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
        Log.i(TAG_INSTALL, "安装回调 status=" + status + " sessionId=" + sessionId + " msg=" + msg);

        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            Intent confirm;
            if (Build.VERSION.SDK_INT >= 33) {
                confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent.class);
            } else {
                confirm = (Intent) intent.getParcelableExtra(Intent.EXTRA_INTENT);
            }
            if (confirm == null) {
                Log.e(TAG_INSTALL, "PENDING_USER_ACTION 但确认 Intent 为空");
                Toast.makeText(this, "没能唤起系统安装界面，请重试一次", Toast.LENGTH_LONG).show();
                return;
            }
            try {
                startActivity(confirm);
            } catch (Exception e) {
                Log.w(TAG_INSTALL, "直接拉起确认页失败，加 NEW_TASK 重试: " + e.getClass().getName(), e);
                try {
                    confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    startActivity(confirm);
                } catch (Exception e2) {
                    Log.e(TAG_INSTALL, "拉起系统安装确认页彻底失败", e2);
                    Toast.makeText(this, "没能唤起系统安装界面，请重试一次", Toast.LENGTH_LONG).show();
                }
            }
            return;
        }

        if (activeInstallSessionId == sessionId) {
            activeInstallSessionId = -1;
        }
        if (status == PackageInstaller.STATUS_SUCCESS) {
            Toast.makeText(this, "安装成功", Toast.LENGTH_SHORT).show();
        } else if (status == PackageInstaller.STATUS_FAILURE_ABORTED) {
            Toast.makeText(this, "已取消安装", Toast.LENGTH_SHORT).show();
        } else if (status == PackageInstaller.STATUS_FAILURE_CONFLICT) {
            Toast.makeText(this, "安装失败：已有签名不同的同名应用", Toast.LENGTH_LONG).show();
        } else if (status == PackageInstaller.STATUS_FAILURE_STORAGE) {
            Toast.makeText(this, "安装失败：存储空间不足", Toast.LENGTH_LONG).show();
        } else if (status == PackageInstaller.STATUS_FAILURE_INVALID) {
            Toast.makeText(this, "安装失败：安装包损坏", Toast.LENGTH_LONG).show();
        } else if (status == PackageInstaller.STATUS_FAILURE_INCOMPATIBLE) {
            Toast.makeText(this, "安装失败：与当前系统不兼容", Toast.LENGTH_LONG).show();
        } else if (status == PackageInstaller.STATUS_FAILURE_BLOCKED) {
            Toast.makeText(this, "安装被系统拦下（检查纯净模式/安全管控）", Toast.LENGTH_LONG).show();
        } else {
            Toast.makeText(this, "安装失败（" + status + "）" + (msg != null ? "：" + msg : ""), Toast.LENGTH_LONG).show();
        }
    }

    /** 安装会话本身失败时的手动兜底：先试专属安装动作，再退回 ACTION_VIEW */
    @SuppressWarnings("deprecation")
    private void fallbackLaunchInstallerIntent(Uri uri, String displayName, Exception primaryError) {
        Uri target = uri;
        if (!"com.filetransfer.app.files".equals(uri.getAuthority())) {
            Uri cached = copyToCache(uri, displayName);
            if (cached != null) {
                target = cached;
            }
        }
        try {
            Intent i = new Intent(Intent.ACTION_INSTALL_PACKAGE);
            i.setData(target);
            i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            i.putExtra(Intent.EXTRA_RETURN_RESULT, false);
            startActivity(i);
            Log.i(TAG_INSTALL, "兜底 ACTION_INSTALL_PACKAGE 成功");
            return;
        } catch (Exception e1) {
            Log.e(TAG_INSTALL, "兜底 ACTION_INSTALL_PACKAGE 失败: " + e1.getClass().getName(), e1);
        }
        try {
            Intent i = new Intent(Intent.ACTION_VIEW);
            i.setDataAndType(target, "application/vnd.android.package-archive");
            i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(i);
            Log.i(TAG_INSTALL, "兜底 ACTION_VIEW 成功");
            return;
        } catch (Exception e2) {
            Log.e(TAG_INSTALL, "兜底 ACTION_VIEW 失败: " + e2.getClass().getName(), e2);
        }
        String why = primaryError == null ? "未知原因" : primaryError.getClass().getSimpleName();
        Toast.makeText(this, "安装没能启动（" + why + "），请重试", Toast.LENGTH_LONG).show();
    }

    private Uri copyToCache(Uri src, String displayName) {
        InputStream in = null;
        OutputStream out = null;
        try {
            in = getContentResolver().openInputStream(src);
            if (in == null) {
                return null;
            }
            File dst = new File(DownloadProvider.rootDir(this), displayName);
            out = new FileOutputStream(dst);
            byte[] buf = new byte[256 * 1024];
            int n;
            while ((n = in.read(buf)) > 0) {
                out.write(buf, 0, n);
            }
            out.flush();
            return DownloadProvider.uriFor(dst);
        } catch (Exception e) {
            return null;
        } finally {
            try {
                if (in != null) {
                    in.close();
                }
            } catch (Exception ignored) {
            }
            try {
                if (out != null) {
                    out.close();
                }
            } catch (Exception ignored) {
            }
        }
    }

    private void startShare(ArrayList<Uri> uris, String text) {
        try {
            Intent intent;
            if (uris.isEmpty()) {
                if (text.length() == 0) {
                    Toast.makeText(this, "没有可转发的内容", Toast.LENGTH_SHORT).show();
                    return;
                }
                intent = new Intent(Intent.ACTION_SEND);
                intent.setType("text/plain");
                intent.putExtra(Intent.EXTRA_TEXT, text);
            } else if (uris.size() == 1) {
                intent = new Intent(Intent.ACTION_SEND);
                String mime = getContentResolver().getType(uris.get(0));
                intent.setType(mime != null ? mime : "*/*");
                intent.putExtra(Intent.EXTRA_STREAM, uris.get(0));
                if (text.length() > 0) {
                    intent.putExtra(Intent.EXTRA_TEXT, text);
                }
            } else {
                intent = new Intent(Intent.ACTION_SEND_MULTIPLE);
                intent.setType("*/*");
                intent.putParcelableArrayListExtra(Intent.EXTRA_STREAM, uris);
                if (text.length() > 0) {
                    intent.putExtra(Intent.EXTRA_TEXT, text);
                }
            }
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            Intent chooser = Intent.createChooser(intent, "转发到…");
            chooser.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(chooser);
        } catch (Exception e) {
            Toast.makeText(this, "没有可用的分享应用", Toast.LENGTH_SHORT).show();
        }
    }

    private String safeName(String name) {
        String s = name.replaceAll("[\\\\/:*?\"<>|]", "_").trim();
        if (s.length() == 0) {
            s = "file";
        }
        return s;
    }

    private String guessMime(String name) {
        int dot = name.lastIndexOf('.');
        String ext = (dot >= 0 && dot < name.length() - 1) ? name.substring(dot + 1).toLowerCase() : "";
        if (ext.equals("apk")) {
            return "application/vnd.android.package-archive";
        }
        if (ext.equals("doc")) {
            return "application/msword";
        }
        if (ext.equals("docx")) {
            return "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
        }
        if (ext.equals("xls")) {
            return "application/vnd.ms-excel";
        }
        if (ext.equals("xlsx")) {
            return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
        }
        if (ext.equals("ppt")) {
            return "application/vnd.ms-powerpoint";
        }
        if (ext.equals("pptx")) {
            return "application/vnd.openxmlformats-officedocument.presentationml.presentation";
        }
        if (ext.equals("pdf")) {
            return "application/pdf";
        }
        if (ext.equals("txt") || ext.equals("log") || ext.equals("md")) {
            return "text/plain";
        }
        String mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext);
        return mime != null ? mime : "*/*";
    }

    // ================= 扫码连接 =================
    /** 用户点了扫码但相机权限还没到手：先把意图存起来，授权通过后再自动进相机 */
    private boolean pendingQrScan = false;

    /** 扫码入口：连接页按钮和网页顶栏按钮都走这里 */
    private void startQrScan() {
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            pendingQrScan = true;
            requestPermissions(new String[]{Manifest.permission.CAMERA}, REQ_CAMERA_QR);
            return;
        }
        launchQrScanner();
    }

    private void launchQrScanner() {
        try {
            Intent it = new Intent(this, QrScanActivity.class);
            startActivityForResult(it, REQ_SCAN_QR);
            applyQrOpenTransition();
        } catch (Exception e) {
            pendingQrScan = false;
            Toast.makeText(this, "无法启动相机扫码", Toast.LENGTH_SHORT).show();
        }
    }

    private void applyQrOpenTransition() {
        // 全版本统一用最稳妥的 overridePendingTransition，避免 API 34 的 overrideActivityTransition
        // 与预测性返回手势冲突导致扫码页白屏/卡死。
        overridePendingTransition(
                R.anim.linkdrop_slide_in_right,
                R.anim.linkdrop_slide_out_left
        );
    }

    /** 扫码结果没拿到时的提示：网页开着就交给网页弹，否则用系统 Toast */
    private void notifyQrError(String msg) {
        if (web != null && web.getVisibility() == View.VISIBLE) {
            evalJs("window.onQrScanError && window.onQrScanError("
                    + org.json.JSONObject.quote(msg) + ")");
        } else {
            Toast.makeText(this, msg, Toast.LENGTH_SHORT).show();
        }
    }

    // ================= 系统回调 =================
    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == REQ_SCAN_QR) {
            handleQrResult(resultCode, data);
            return;
        }
        if (requestCode != FILE_REQUEST) {
            super.onActivityResult(requestCode, resultCode, data);
            return;
        }
        if (fileCallback == null) {
            return;
        }
        Uri[] results = null;
        if (resultCode == RESULT_OK && data != null) {
            if (data.getClipData() != null) {
                int count = data.getClipData().getItemCount();
                results = new Uri[count];
                for (int i = 0; i < count; i++) {
                    results[i] = data.getClipData().getItemAt(i).getUri();
                }
            } else if (data.getData() != null) {
                results = new Uri[]{data.getData()};
            }
        }
        if (results != null) {
            for (Uri u : results) {
                // 持久化读取权限：不支持的第三方选择器会抛异常，静默跳过即可
                try {
                    getContentResolver().takePersistableUriPermission(
                            u, Intent.FLAG_GRANT_READ_URI_PERMISSION);
                } catch (Exception ignored) {
                }
                recordLocalPick(u);
            }
        }
        fileCallback.onReceiveValue(results);
        fileCallback = null;
    }

    /** 扫码页回来：合法地址就去连接，别的码提示一句并留在原地 */
    private void handleQrResult(int resultCode, Intent data) {
        pendingQrScan = false;
        if (resultCode != RESULT_OK || data == null) {
            return;   // 用户自己按返回取消的，不提示
        }
        String raw = data.getStringExtra("SCAN_RESULT");
        if (raw == null || raw.trim().length() == 0) {
            notifyQrError("扫码失败，请重试");
            return;
        }
        final String addr = raw.trim();
        // 设备圈邀请二维码：JSON、LDGROUP| 或带 ticket 参数链接 -> 走加圈协议（获取 group_key + 对账），
        // 绝不调用 loadServer 把对方机器当成服务器。
        boolean looksInvite = addr.startsWith("{") || addr.startsWith("LDGROUP|")
                || ((addr.startsWith("http://") || addr.startsWith("https://"))
                    && (addr.contains("ticket=") || addr.contains("type=invite")));
        if (looksInvite) {
            installExecutor.execute(new Runnable() {
                @Override
                public void run() {
                    final String res = AndroidNodeRuntime.get(MainActivity.this).joinByInviteText(addr);
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            if ("ok".equals(res)) {
                                if (web == null || web.getVisibility() != View.VISIBLE) {
                                    loadServer(AndroidNodeRuntime.get(MainActivity.this).getLocalBaseUrl());
                                } else {
                                    evalJs("window.__reloadHistory && window.__reloadHistory();");
                                }
                                evalJs("window.onGroupJoined && window.onGroupJoined(true)");
                                Toast.makeText(MainActivity.this, "已加入设备圈", Toast.LENGTH_SHORT).show();
                            } else {
                                notifyQrError(res);
                            }
                        }
                    });
                }
            });
            return;
        }
        // 只认 http/https 开头、带端口、主机是局域网 IP 的地址，别的二维码不当连接码用
        if (!addr.startsWith("http://") && !addr.startsWith("https://")) {
            notifyQrError("这不是 LinkDrop 连接码，请扫电脑上的二维码");
            return;
        }
        Uri u = Uri.parse(addr);
        String host = u.getHost();
        if (host == null || u.getPort() <= 0 || !isLanHost(host)) {
            notifyQrError("这不是 LinkDrop 连接码，请扫电脑上的二维码");
            return;
        }
        if (web != null && web.getVisibility() == View.VISIBLE) {
            // 已经连着一台电脑：这次是「换一台」，先让网页知道要切走了
            evalJs("window.onQrScanned && window.onQrScanned(" + org.json.JSONObject.quote(addr) + ")");
        }
        // onQrScanned 回调只是打个招呼，真正的连接紧接着就开始，两者在同一个主线程消息里排队，不会互相打断
        loadServer(addr);
    }

    /** 判断扫码得到的主机名是不是局域网地址：IPv4 私有网段、IPv6 本地链路地址，或者以 .local 结尾的主机名 */
    private boolean isLanHost(String host) {
        if (host == null) {
            return false;
        }
        String h = host.toLowerCase();
        if (h.equals("localhost") || h.endsWith(".local")) {
            return true;
        }
        if (h.indexOf(':') >= 0) {
            // IPv6：只认本地链路 fe80::/10 和唯一本地地址 fc00::/7
            return h.startsWith("fe80:") || h.startsWith("fc") || h.startsWith("fd");
        }
        String[] p = h.split("\\.");
        if (p.length != 4) {
            return false;
        }
        int[] n = new int[4];
        for (int i = 0; i < 4; i++) {
            try {
                n[i] = Integer.parseInt(p[i]);
            } catch (NumberFormatException e) {
                return false;
            }
            if (n[i] < 0 || n[i] > 255) {
                return false;
            }
        }
        // 10.x.x.x、172.16-31.x.x、192.168.x.x 三段私有地址，外加 169.254.x.x 链路本地地址
        return n[0] == 10
                || (n[0] == 172 && n[1] >= 16 && n[1] <= 31)
                || (n[0] == 192 && n[1] == 168)
                || (n[0] == 169 && n[1] == 254);
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_CAMERA_QR && pendingQrScan) {
            pendingQrScan = false;
            boolean granted = grantResults.length > 0
                    && grantResults[0] == PackageManager.PERMISSION_GRANTED;
            if (granted) {
                launchQrScanner();
            } else {
                // 第一次拒绝：系统还允许再问，提示一句就行；勾了「不再询问」或系统策略禁用：只能去设置里开
                boolean rational = shouldShowRequestPermissionRationale(Manifest.permission.CAMERA);
                notifyQrError(rational ? "需要相机权限才能扫码" : "相机权限已关闭，正在打开设置，请手动开启");
                if (!rational) {
                    openAppSettings();
                }
            }
        }
    }

    /** 跳到本应用的系统设置页，用户自己去把相机权限打开 */
    private void openAppSettings() {
        try {
            Intent it = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.fromParts("package", getPackageName(), null));
            it.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(it);
        } catch (Exception ignored) {
            // 极个别 ROM 没有设置页，上面已经弹过 Toast，这里不再重复提示
        }
    }

    // ================= 本机原文件：msg_id -> original_uri 持久化映射 =================
    /** 记下用户刚选中的原始文件，等上传完成拿到 msg_id 后再绑定 */
    private void recordLocalPick(Uri uri) {
        if (uri == null) {
            return;
        }
        try {
            String name = "";
            long size = 0L;
            Cursor c = null;
            try {
                c = getContentResolver().query(uri,
                        new String[]{OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE},
                        null, null, null);
                if (c != null && c.moveToFirst()) {
                    int ni = c.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                    int si = c.getColumnIndex(OpenableColumns.SIZE);
                    if (ni >= 0) {
                        name = c.getString(ni);
                    }
                    if (si >= 0 && !c.isNull(si)) {
                        size = c.getLong(si);
                    }
                }
            } finally {
                if (c != null) {
                    c.close();
                }
            }
            String mime = getContentResolver().getType(uri);
            JSONArray arr = new JSONArray(prefs.getString(KEY_LOCAL_PENDING, "[]"));
            JSONObject o = new JSONObject();
            o.put("uri", uri.toString());
            o.put("name", name == null ? "" : name);
            o.put("mime", mime == null ? "" : mime);
            o.put("size", size);
            o.put("ts", System.currentTimeMillis());
            arr.put(o);
            // 只保留最近 30 条，避免无限增长
            while (arr.length() > 30) {
                arr.remove(0);
            }
            prefs.edit().putString(KEY_LOCAL_PENDING, arr.toString()).apply();
        } catch (Exception ignored) {
        }
    }

    /** 上传完成：按文件名 + 大小把 msg_id 绑到刚选中的原始 Uri 上 */
    private boolean bindLocalFile(String msgId, String fileName, long size) {
        if (msgId == null || msgId.length() == 0) {
            return false;
        }
        try {
            JSONArray arr = new JSONArray(prefs.getString(KEY_LOCAL_PENDING, "[]"));
            String want = fileName == null ? "" : fileName;
            int hit = -1;
            for (int i = arr.length() - 1; i >= 0; i--) {
                JSONObject o = arr.getJSONObject(i);
                if (want.length() > 0 && want.equals(o.optString("name", ""))
                        && (size <= 0 || o.optLong("size", 0L) == size)) {
                    hit = i;
                    break;   // 同名不同大小绝不能绑错本机原文件
                }
            }
            if (hit < 0) {
                return false;
            }
            JSONObject picked = arr.getJSONObject(hit);
            arr.remove(hit);
            JSONObject map = new JSONObject(prefs.getString(KEY_LOCAL_MAP, "{}"));
            map.put(msgId, picked);
            prefs.edit()
                    .putString(KEY_LOCAL_PENDING, arr.toString())
                    .putString(KEY_LOCAL_MAP, map.toString())
                    .apply();
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    /** 取 msg_id 绑定的原始 Uri，并校验现在还读不读得到 */
    private Uri readableLocalUri(String msgId) {
        if (msgId == null || msgId.length() == 0) {
            return null;
        }
        try {
            JSONObject map = new JSONObject(prefs.getString(KEY_LOCAL_MAP, "{}"));
            JSONObject o = map.optJSONObject(msgId);
            if (o == null) {
                return null;
            }
            String s = o.optString("uri", "");
            if (s.length() == 0) {
                return null;
            }
            Uri uri = Uri.parse(s);
            AssetFileDescriptor afd = null;
            try {
                afd = getContentResolver().openAssetFileDescriptor(uri, "r");
                if (afd == null) {
                    return null;
                }
            } catch (SecurityException e) {
                // 临时授权过期或被撤销：映射作废，交给下一级
                map.remove(msgId);
                prefs.edit().putString(KEY_LOCAL_MAP, map.toString()).apply();
                return null;
            } catch (Exception e) {
                return null;
            } finally {
                if (afd != null) {
                    try {
                        afd.close();
                    } catch (Exception ignored) {
                    }
                }
            }
            return uri;
        } catch (Exception e) {
            return null;
        }
    }

    private String localMime(String msgId) {
        try {
            JSONObject map = new JSONObject(prefs.getString(KEY_LOCAL_MAP, "{}"));
            JSONObject o = map.optJSONObject(msgId);
            return o == null ? "" : o.optString("mime", "");
        } catch (Exception e) {
            return "";
        }
    }

    /** 用给定 Uri 拉起系统程序；.apk 直接拉安装器 */
    private void openUri(final Uri uri, final String displayName, final String mimeOverride) {
        ui.post(new Runnable() {
            @Override
            public void run() {
                try {
                    String name = safeName(displayName == null || displayName.length() == 0
                            ? "file" : displayName);
                    String mime = mimeOverride != null && mimeOverride.length() > 0
                            ? mimeOverride : guessMime(name);
                    if ("application/vnd.android.package-archive".equals(guessMime(name))) {
                        launchInstaller(uri, name);
                        return;
                    }
                    Intent intent = new Intent(Intent.ACTION_VIEW);
                    intent.setDataAndType(uri, mime);
                    intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                            | Intent.FLAG_ACTIVITY_NEW_TASK);
                    try {
                        startActivity(intent);
                    } catch (Exception e) {
                        Intent chooser = Intent.createChooser(intent, "选择打开方式");
                        chooser.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                        startActivity(chooser);
                    }
                } catch (Exception e) {
                    Toast.makeText(MainActivity.this,
                            "没有可打开此文件的应用，请安装对应阅读器（" + displayName + "）",
                            Toast.LENGTH_LONG).show();
                }
            }
        });
    }

    @Override
    protected void onResume() {
        super.onResume();
        // 用户在系统设置里打开了「安装未知应用」回来：把刚才挂起的 apk 装上
        if (pendingInstallUri != null && getPackageManager().canRequestPackageInstalls()) {
            Uri uri = pendingInstallUri;
            String name = pendingInstallName;
            pendingInstallUri = null;
            launchInstaller(uri, name);
        }
        // 切回前台：立刻重新连接已记住的设备并触发一次对账，不依赖 15 秒轮询
        try { AndroidNodeRuntime.get(this).kickSync(); } catch (Exception ignored) { }
        // 切回前台：让页面重连 WebSocket 并补拉离线期间的新消息
        if (web != null && web.getVisibility() == View.VISIBLE) {
            web.evaluateJavascript("window.__onResume && window.__onResume();", null);
        }
    }

    @Override
    public void onBackPressed() {
        // Android 13+ 走 OnBackInvokedCallback，这里只服务更早的版本
        handleBackFallback();
    }

    @Override
    protected void onDestroy() {
        stopDiscovery();
        saveExec.shutdownNow();
        autoRecvExec.shutdownNow();
        saveHighExec.shutdownNow();
        installExecutor.shutdownNow();
        if (web != null) {
            web.destroy();
        }
        super.onDestroy();
    }
}
