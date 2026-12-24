package com.filetransfer.app;

import android.Manifest;
import android.animation.Animator;
import android.animation.AnimatorListenerAdapter;
import android.animation.ValueAnimator;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Canvas; //FIX: 绘制微信风格纯白返回箭头
import android.graphics.Color;
import android.graphics.ColorFilter; //FIX: 自定义返回箭头 Drawable 依赖
import android.graphics.Paint; //FIX: 绘制返回箭头描边
import android.graphics.Path; //FIX: 绘制返回箭头路径
import android.graphics.PixelFormat; //FIX: 自定义 Drawable 透明度
import android.graphics.Rect; //FIX: 计算返回箭头居中边界
import android.graphics.Typeface;
import android.graphics.drawable.Drawable; //FIX: 无底色返回箭头 Drawable
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.os.Bundle;
import android.util.TypedValue;
import android.view.DisplayCutout; //FIX: API 28-29 挖孔区安全高度适配
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowInsetsController; //FIX: API 30+ 强制白色状态栏/导航栏图标
import android.view.WindowManager;
import android.view.animation.DecelerateInterpolator;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.window.BackEvent;
import android.window.OnBackAnimationCallback;
import android.window.OnBackInvokedCallback;
import android.window.OnBackInvokedDispatcher;

import com.google.zxing.BarcodeFormat;
import com.google.zxing.ResultPoint;
import com.journeyapps.barcodescanner.BarcodeCallback;
import com.journeyapps.barcodescanner.BarcodeResult;
import com.journeyapps.barcodescanner.DefaultDecoderFactory;
import com.journeyapps.barcodescanner.DecoratedBarcodeView;

import java.util.Collections;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

public class QrScanActivity extends Activity {

    public static final String SCAN_RESULT = "SCAN_RESULT";
    private static final int TOP_BAR_CONTENT_DP = 48;
    private static final int TOP_BAR_PAD_V_DP = 6;
    private static final int HINT_MIN_BOTTOM_DP = 90; //FIX: 底部提示文字相对导航栏最小留白提升至 90dp
    private static final int HINT_BELOW_FRAME_DP = 24; //FIX: 提示文字置于取景框下沿下方 24dp（30dp 以内）
    private static final float COMMIT_PROGRESS_THRESHOLD = 0.35f;
    private static final float COMMIT_DRAG_RATIO_THRESHOLD = 0.32f;

    private FrameLayout rootLayout;
    private LinearLayout topBar;
    private DecoratedBarcodeView barcodeView;
    private TextView hintView;
    private int lastBottomInset = 0; //FIX: 记录底部系统栏高度用于动态定位 hintView

    private final AtomicBoolean handled = new AtomicBoolean(false);
    private final AtomicBoolean finishing = new AtomicBoolean(false);

    private Object backCallback = null;
    private ValueAnimator settleAnimator = null;
    private boolean isDraggingBack = false;
    private float dragStartX = 0f;
    private boolean hasDragStartX = false;
    private float lastTouchX = 0f;
    private float lastVelocityX = 0f;
    private long lastMoveTimeMs = 0L;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        requestWindowFeature(Window.FEATURE_NO_TITLE);
        super.onCreate(savedInstanceState);

        if (!hasCameraPermission()) {
            finishSilently();
            return;
        }

        configureSystemBars();
        buildUi();
        enforceLightSystemBarIcons(); //FIX: setContentView 后再次确保状态栏/导航栏图标为白色
        applyInsetsListener();
        setupBackHandler();
        initScanner();
    }

    private boolean hasCameraPermission() {
        if (Build.VERSION.SDK_INT >= 23) {
            return checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED;
        }
        return true;
    }

    private void configureSystemBars() {
        Window window = getWindow();
        if (window == null) {
            return;
        }
        window.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
        window.clearFlags(WindowManager.LayoutParams.FLAG_TRANSLUCENT_STATUS);
        window.clearFlags(WindowManager.LayoutParams.FLAG_TRANSLUCENT_NAVIGATION);
        window.setStatusBarColor(Color.TRANSPARENT);
        window.setNavigationBarColor(Color.BLACK);

        //FIX: 允许内容延伸至挖孔/状态栏区域，消除系统默认在状态栏顶部截断黑带导致的错位分界
        if (Build.VERSION.SDK_INT >= 28) {
            WindowManager.LayoutParams lp = window.getAttributes();
            lp.layoutInDisplayCutoutMode =
                    WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
            window.setAttributes(lp);
        }

        //FIX: 禁止 Android 10+ 自动在透明状态栏上叠加半透明遮罩造成色差
        if (Build.VERSION.SDK_INT >= 29) {
            window.setStatusBarContrastEnforced(false);
            window.setNavigationBarContrastEnforced(false);
        }

        if (Build.VERSION.SDK_INT >= 30) {
            window.setDecorFitsSystemWindows(false);
        } else {
            int flags = View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                    | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                    | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION;
            window.getDecorView().setSystemUiVisibility(flags);
        }

        enforceLightSystemBarIcons(); //FIX: 统一通过新旧 API 保持状态栏图标为白色
    }

    //FIX: Android 11+ 使用 WindowInsetsController 清除浅色状态栏标记，避免真机上图标变黑隐身
    private void enforceLightSystemBarIcons() {
        Window window = getWindow();
        if (window == null) {
            return;
        }
        View decor = window.getDecorView();
        if (Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController controller = window.getInsetsController();
            if (controller != null) {
                controller.setSystemBarsAppearance(
                        0,
                        WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                                | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
                );
            }
        } else if (Build.VERSION.SDK_INT >= 23 && decor != null) {
            int vis = decor.getSystemUiVisibility();
            vis &= ~View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
            if (Build.VERSION.SDK_INT >= 26) {
                vis &= ~View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
            }
            decor.setSystemUiVisibility(vis);
        }
    }

    private void buildUi() {
        rootLayout = new FrameLayout(this);
        rootLayout.setBackgroundColor(Color.BLACK);
        rootLayout.setLayoutParams(new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
        ));

        barcodeView = new DecoratedBarcodeView(this);
        barcodeView.setLayoutParams(new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
        ));
        try {
            barcodeView.setStatusText("");
            //FIX: 彻底隐藏 ZXing 自带底部「请将条码置于取景框内扫描。」提示，避免贴边重影
            if (barcodeView.getStatusView() != null) {
                barcodeView.getStatusView().setVisibility(View.GONE);
            }
        } catch (Throwable ignored) {
        }
        rootLayout.addView(barcodeView);

        topBar = new LinearLayout(this);
        topBar.setOrientation(LinearLayout.HORIZONTAL);
        topBar.setGravity(Gravity.CENTER_VERTICAL);
        topBar.setBackgroundColor(Color.BLACK); //FIX: 改用实色深黑，与状态栏区域无缝统一，彻底消除半透明色差分界
        topBar.setLayoutParams(new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                dp(TOP_BAR_CONTENT_DP + TOP_BAR_PAD_V_DP * 2)
        ));

        int slotSize = dp(48);

        //FIX: 去掉灰圆底与细小「‹」字符，改为无背景、垂直居中的微信风格细长纯白左箭头，保留 48dp 点击区
        View backBtn = new View(this);
        backBtn.setBackground(createBackChevronDrawable());
        backBtn.setClickable(true);
        backBtn.setFocusable(true);
        backBtn.setContentDescription("返回");
        LinearLayout.LayoutParams backLp = new LinearLayout.LayoutParams(slotSize, slotSize);
        backLp.gravity = Gravity.CENTER_VERTICAL;
        backBtn.setLayoutParams(backLp);
        backBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                triggerBackByButton();
            }
        });

        TextView titleView = new TextView(this);
        titleView.setText("扫一扫");
        titleView.setTextColor(Color.WHITE);
        titleView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 17);
        titleView.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        titleView.setGravity(Gravity.CENTER);
        titleView.setIncludeFontPadding(false);
        titleView.setSingleLine(true);
        LinearLayout.LayoutParams titleLp = new LinearLayout.LayoutParams(
                0,
                slotSize,
                1.0f
        );
        titleLp.gravity = Gravity.CENTER_VERTICAL;
        titleView.setLayoutParams(titleLp);

        View rightSpacer = new View(this);
        LinearLayout.LayoutParams rightLp = new LinearLayout.LayoutParams(slotSize, slotSize);
        rightLp.gravity = Gravity.CENTER_VERTICAL;
        rightSpacer.setLayoutParams(rightLp);

        topBar.addView(backBtn);
        topBar.addView(titleView);
        topBar.addView(rightSpacer);
        rootLayout.addView(topBar);

        hintView = new TextView(this);
        hintView.setText("对准电脑上的二维码即可连接");
        hintView.setTextColor(Color.parseColor("#E6FFFFFF"));
        hintView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        hintView.setGravity(Gravity.CENTER);
        int padH = dp(18);
        int padV = dp(8);
        hintView.setPadding(padH, padV, padH, padV);
        GradientDrawable hintBg = new GradientDrawable();
        hintBg.setCornerRadius(dp(999));
        hintBg.setColor(Color.parseColor("#73000000"));
        hintView.setBackground(hintBg);
        FrameLayout.LayoutParams hintLp = new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.WRAP_CONTENT,
                FrameLayout.LayoutParams.WRAP_CONTENT,
                Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL
        );
        hintLp.bottomMargin = dp(HINT_MIN_BOTTOM_DP); //FIX: 初始底部间距由 64dp 上移至 90dp，后续随布局对齐取景框下方
        hintView.setLayoutParams(hintLp);
        rootLayout.addView(hintView);

        //FIX: 监听根容器尺寸就绪，按真实取景框高度将 hintView 精确定位到取景框下沿下方 24dp 处
        rootLayout.addOnLayoutChangeListener(new View.OnLayoutChangeListener() {
            @Override
            public void onLayoutChange(
                    View v, int left, int top, int right, int bottom,
                    int oldLeft, int oldTop, int oldRight, int oldBottom) {
                if ((right - left) != (oldRight - oldLeft) || (bottom - top) != (oldBottom - oldTop)) {
                    updateHintPosition();
                }
            }
        });

        setContentView(rootLayout);
    }

    //FIX: 绘制微信风格的干净白色左箭头（chevron），无背景、圆角描边、绝对垂直居中
    private Drawable createBackChevronDrawable() {
        final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        paint.setColor(Color.WHITE);
        paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeWidth(dpFloat(2.2f));
        paint.setStrokeCap(Paint.Cap.ROUND);
        paint.setStrokeJoin(Paint.Join.ROUND);
        final Path path = new Path();
        final float halfW = dpFloat(4.8f);
        final float halfH = dpFloat(9.5f);

        return new Drawable() {
            @Override
            public void draw(Canvas canvas) {
                Rect b = getBounds();
                float cx = b.exactCenterX();
                float cy = b.exactCenterY();
                path.reset();
                path.moveTo(cx + halfW, cy - halfH);
                path.lineTo(cx - halfW, cy);
                path.lineTo(cx + halfW, cy + halfH);
                canvas.drawPath(path, paint);
            }

            @Override
            public void setAlpha(int alpha) {
                paint.setAlpha(alpha);
                invalidateSelf();
            }

            @Override
            public void setColorFilter(ColorFilter colorFilter) {
                paint.setColorFilter(colorFilter);
                invalidateSelf();
            }

            @Override
            public int getOpacity() {
                return PixelFormat.TRANSLUCENT;
            }
        };
    }

    //FIX: 根据 DecoratedBarcodeView 默认居中正方形取景框（边长约 min(W,H)*0.8）计算 hintView 位置
    private void updateHintPosition() {
        if (rootLayout == null || hintView == null) {
            return;
        }
        int rootW = rootLayout.getWidth();
        int rootH = rootLayout.getHeight();
        if (rootW <= 0 || rootH <= 0) {
            rootW = getResources().getDisplayMetrics().widthPixels;
            rootH = getResources().getDisplayMetrics().heightPixels;
        }
        int hintH = hintView.getHeight() > 0 ? hintView.getHeight() : dp(36);
        int frameBottom = rootH / 2 + Math.round(Math.min(rootW, rootH) * 0.40f);
        int belowFrameBottomMargin = rootH - (frameBottom + dp(HINT_BELOW_FRAME_DP) + hintH);
        int minBottomMargin = lastBottomInset + dp(HINT_MIN_BOTTOM_DP);
        int targetBottomMargin = Math.max(minBottomMargin, belowFrameBottomMargin);

        ViewGroup.LayoutParams hlp = hintView.getLayoutParams();
        if (hlp instanceof FrameLayout.LayoutParams) {
            FrameLayout.LayoutParams flp = (FrameLayout.LayoutParams) hlp;
            if (flp.bottomMargin != targetBottomMargin) {
                flp.bottomMargin = targetBottomMargin;
                hintView.setLayoutParams(flp);
            }
        }
    }

    private void applyInsetsListener() {
        if (rootLayout == null || topBar == null) {
            return;
        }
        rootLayout.setOnApplyWindowInsetsListener(new View.OnApplyWindowInsetsListener() {
            @Override
            public WindowInsets onApplyWindowInsets(View v, WindowInsets insets) {
                int topInset = 0;
                int bottomInset = 0;
                int leftInset = 0;
                int rightInset = 0;

                if (Build.VERSION.SDK_INT >= 30) {
                    //FIX: 同时纳入 systemBars 与 displayCutout，确保顶栏无缝包住药丸挖孔与状态栏
                    android.graphics.Insets sysBars = insets.getInsets(
                            WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                    topInset = sysBars.top;
                    bottomInset = sysBars.bottom;
                    leftInset = sysBars.left;
                    rightInset = sysBars.right;
                } else {
                    topInset = insets.getSystemWindowInsetTop();
                    bottomInset = insets.getSystemWindowInsetBottom();
                    leftInset = insets.getSystemWindowInsetLeft();
                    rightInset = insets.getSystemWindowInsetRight();
                    if (Build.VERSION.SDK_INT >= 28) {
                        DisplayCutout cutout = insets.getDisplayCutout();
                        if (cutout != null) {
                            topInset = Math.max(topInset, cutout.getSafeInsetTop());
                        }
                    }
                }

                int padV = dp(TOP_BAR_PAD_V_DP);
                int padH = dp(4); //FIX: 缩小左右内边距使无底色返回箭头贴近左侧标准微信间距，同时保持标题居中
                ViewGroup.LayoutParams topLp = topBar.getLayoutParams();
                if (topLp != null) {
                    topLp.height = topInset + padV + dp(TOP_BAR_CONTENT_DP) + padV;
                    topBar.setLayoutParams(topLp);
                }
                topBar.setPadding(leftInset + padH, topInset + padV, rightInset + padH, padV);

                lastBottomInset = bottomInset; //FIX: 更新底部安全区并同步刷新 hintView 高度
                updateHintPosition();

                if (Build.VERSION.SDK_INT >= 30) {
                    return WindowInsets.CONSUMED;
                }
                return insets.consumeSystemWindowInsets();
            }
        });
        rootLayout.requestApplyInsets();
    }

    private void initScanner() {
        barcodeView.setDecoderFactory(new DefaultDecoderFactory(
                Collections.singletonList(BarcodeFormat.QR_CODE)));
        barcodeView.decodeSingle(new BarcodeCallback() {
            @Override
            public void barcodeResult(BarcodeResult result) {
                if (result == null || finishing.get()) {
                    return;
                }
                String text = result.getText();
                if (text == null || text.length() == 0) {
                    return;
                }
                if (!handled.compareAndSet(false, true)) {
                    return;
                }
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        Intent data = new Intent();
                        data.putExtra(SCAN_RESULT, text);
                        setResult(Activity.RESULT_OK, data);
                        finishWithExitTransition(false);
                    }
                });
            }

            @Override
            public void possibleResultPoints(List<ResultPoint> resultPoints) {
            }
        });
    }

    private void setupBackHandler() {
        if (Build.VERSION.SDK_INT >= 34) {
            OnBackAnimationCallback cb = new OnBackAnimationCallback() {
                @Override
                public void onBackStarted(BackEvent backEvent) {
                    onPredictiveBackStarted(backEvent);
                }

                @Override
                public void onBackProgressed(BackEvent backEvent) {
                    onPredictiveBackProgressed(backEvent);
                }

                @Override
                public void onBackCancelled() {
                    onPredictiveBackCancelled();
                }

                @Override
                public void onBackInvoked() {
                    onPredictiveBackInvoked();
                }
            };
            backCallback = cb;
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT,
                    cb
            );
        } else if (Build.VERSION.SDK_INT >= 33) {
            OnBackInvokedCallback cb = new OnBackInvokedCallback() {
                @Override
                public void onBackInvoked() {
                    triggerBackByButton();
                }
            };
            backCallback = cb;
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT,
                    cb
            );
        }
    }

    private void onPredictiveBackStarted(BackEvent backEvent) {
        cancelSettleAnimator();
        isDraggingBack = true;
        hasDragStartX = false;
        lastVelocityX = 0f;
        lastMoveTimeMs = System.currentTimeMillis();
        if (backEvent != null) {
            float tx = backEvent.getTouchX();
            if (!Float.isNaN(tx) && tx >= 0f) {
                dragStartX = tx;
                lastTouchX = tx;
                hasDragStartX = true;
            }
        }
    }

    private void onPredictiveBackProgressed(BackEvent backEvent) {
        if (rootLayout == null || backEvent == null || finishing.get()) {
            return;
        }
        cancelSettleAnimator();
        isDraggingBack = true;

        int width = rootLayout.getWidth();
        if (width <= 0) {
            width = getResources().getDisplayMetrics().widthPixels;
        }

        float tx = backEvent.getTouchX();
        long now = System.currentTimeMillis();
        if (!Float.isNaN(tx) && tx >= 0f) {
            if (!hasDragStartX) {
                dragStartX = tx;
                lastTouchX = tx;
                lastMoveTimeMs = now;
                hasDragStartX = true;
            } else {
                long dt = now - lastMoveTimeMs;
                if (dt > 0L) {
                    lastVelocityX = (tx - lastTouchX) / (float) dt;
                }
                lastTouchX = tx;
                lastMoveTimeMs = now;
            }
        }

        float progress = backEvent.getProgress();
        if (progress < 0f) {
            progress = 0f;
        } else if (progress > 1f) {
            progress = 1f;
        }

        float deltaX = hasDragStartX ? Math.max(0f, lastTouchX - dragStartX) : 0f;
        float progressTx = progress * width * 0.72f;
        float targetTx = Math.max(deltaX, progressTx);
        if (targetTx > width) {
            targetTx = width;
        }

        rootLayout.setTranslationX(targetTx);
    }

    private void onPredictiveBackCancelled() {
        isDraggingBack = false;
        hasDragStartX = false;
        lastVelocityX = 0f;
        animateSnapBack();
    }

    private void onPredictiveBackInvoked() {
        if (finishing.get()) {
            return;
        }
        int width = rootLayout != null ? rootLayout.getWidth() : 0;
        if (width <= 0) {
            width = getResources().getDisplayMetrics().widthPixels;
        }
        float currentTx = rootLayout != null ? Math.max(0f, rootLayout.getTranslationX()) : 0f;
        float ratio = width > 0 ? (currentTx / (float) width) : 1f;

        boolean fastSwipeRight = lastVelocityX > 0.85f && ratio > 0.12f;
        boolean passedThreshold = ratio >= COMMIT_DRAG_RATIO_THRESHOLD
                || (!isDraggingBack && COMMIT_PROGRESS_THRESHOLD >= 0.35f);

        isDraggingBack = false;
        hasDragStartX = false;
        lastVelocityX = 0f;

        if (fastSwipeRight || passedThreshold || currentTx == 0f) {
            setResult(Activity.RESULT_CANCELED);
            finishWithExitTransition(true);
        } else {
            animateSnapBack();
        }
    }

    private void triggerBackByButton() {
        if (finishing.get()) {
            return;
        }
        setResult(Activity.RESULT_CANCELED);
        finishWithExitTransition(false);
    }

    private void animateSnapBack() {
        if (rootLayout == null || finishing.get()) {
            return;
        }
        cancelSettleAnimator();
        final float startTx = rootLayout.getTranslationX();
        if (Math.abs(startTx) < 0.5f) {
            rootLayout.setTranslationX(0f);
            return;
        }
        settleAnimator = ValueAnimator.ofFloat(startTx, 0f);
        settleAnimator.setDuration(180L);
        settleAnimator.setInterpolator(new DecelerateInterpolator(2.0f));
        settleAnimator.addUpdateListener(new ValueAnimator.AnimatorUpdateListener() {
            @Override
            public void onAnimationUpdate(ValueAnimator animation) {
                if (rootLayout != null) {
                    Float v = (Float) animation.getAnimatedValue();
                    rootLayout.setTranslationX(v != null ? v.floatValue() : 0f);
                }
            }
        });
        settleAnimator.start();
    }

    private void finishWithExitTransition(boolean fromInteractiveDrag) {
        if (!finishing.compareAndSet(false, true)) {
            return;
        }
        cancelSettleAnimator();

        int width = rootLayout != null ? rootLayout.getWidth() : 0;
        if (width <= 0) {
            width = getResources().getDisplayMetrics().widthPixels;
        }
        final float currentTx = rootLayout != null ? Math.max(0f, rootLayout.getTranslationX()) : 0f;
        final float remainingRatio = width > 0 ? Math.max(0f, Math.min(1f, (width - currentTx) / (float) width)) : 1f;

        if (fromInteractiveDrag && rootLayout != null && currentTx > 0f && remainingRatio > 0.04f) {
            long duration = Math.max(60L, (long) (220f * remainingRatio)); //FIX: 与 220ms 退出转场时长对齐
            settleAnimator = ValueAnimator.ofFloat(currentTx, (float) width);
            settleAnimator.setDuration(duration);
            settleAnimator.setInterpolator(new DecelerateInterpolator(1.6f));
            settleAnimator.addUpdateListener(new ValueAnimator.AnimatorUpdateListener() {
                @Override
                public void onAnimationUpdate(ValueAnimator animation) {
                    if (rootLayout != null) {
                        Float v = (Float) animation.getAnimatedValue();
                        rootLayout.setTranslationX(v != null ? v.floatValue() : 0f);
                    }
                }
            });
            settleAnimator.addListener(new AnimatorListenerAdapter() {
                @Override
                public void onAnimationEnd(Animator animation) {
                    completeFinish(true);
                }
            });
            settleAnimator.start();
            return;
        }

        completeFinish(false);
    }

    private void completeFinish(boolean skippedWindowExitAnim) {
        finish();
        if (skippedWindowExitAnim) {
            overridePendingTransition(0, 0);
        } else {
            applyExitTransition();
        }
    }

    private void finishSilently() {
        finishing.set(true);
        finish();
        overridePendingTransition(0, 0);
    }

    private void applyExitTransition() {
        int inAnim = R.anim.linkdrop_slide_in_left;
        int outAnim = R.anim.linkdrop_slide_out_right;
        overridePendingTransition(inAnim, outAnim);
    }

    private void cancelSettleAnimator() {
        if (settleAnimator != null) {
            settleAnimator.cancel();
            settleAnimator = null;
        }
    }

    private int dp(int value) {
        float density = getResources().getDisplayMetrics().density;
        return Math.round(value * density);
    }

    //FIX: 浮点 dp 转换，用于精确绘制返回箭头线宽与几何尺寸
    private float dpFloat(float value) {
        return value * getResources().getDisplayMetrics().density;
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK && Build.VERSION.SDK_INT < 33) {
            triggerBackByButton();
            return true;
        }
        if (barcodeView != null) {
            return barcodeView.onKeyDown(keyCode, event) || super.onKeyDown(keyCode, event);
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (barcodeView != null && !finishing.get()) {
            barcodeView.resume();
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (barcodeView != null) {
            barcodeView.pause();
        }
    }

    @Override
    protected void onDestroy() {
        cancelSettleAnimator();
        if (Build.VERSION.SDK_INT >= 33 && backCallback != null) {
            try {
                if (Build.VERSION.SDK_INT >= 34) {
                    getOnBackInvokedDispatcher().unregisterOnBackInvokedCallback(
                            (OnBackAnimationCallback) backCallback
                    );
                } else {
                    getOnBackInvokedDispatcher().unregisterOnBackInvokedCallback(
                            (OnBackInvokedCallback) backCallback
                    );
                }
            } catch (Throwable ignored) {
            }
            backCallback = null;
        }
        super.onDestroy();
    }
}
