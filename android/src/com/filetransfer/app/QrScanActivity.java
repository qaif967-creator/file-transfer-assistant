package com.filetransfer.app;

import android.Manifest;
import android.animation.Animator;
import android.animation.AnimatorListenerAdapter;
import android.animation.ValueAnimator;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.ColorFilter;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.PixelFormat;
import android.graphics.Rect;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.os.Bundle;
import android.util.TypedValue;
import android.view.DisplayCutout;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.view.animation.DecelerateInterpolator;
import android.widget.FrameLayout;
import android.widget.ImageView;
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

/**
 * 扫一扫：仿微信全屏相机预览（预览延伸到状态栏下面，不再用黑色顶栏盖住状态栏）。
 * 左上角半透明圆形 × 关闭，右上角圆形手电筒开关，底部提示胶囊。
 */
public class QrScanActivity extends Activity {

    public static final String SCAN_RESULT = "SCAN_RESULT";
    private static final int CONTROL_SIZE_DP = 40;
    private static final int CONTROL_MARGIN_DP = 16;
    private static final int CONTROL_TOP_GAP_DP = 10;
    private static final int HINT_BOTTOM_DP = 64;
    private static final float COMMIT_PROGRESS_THRESHOLD = 0.35f;
    private static final float COMMIT_DRAG_RATIO_THRESHOLD = 0.32f;

    private FrameLayout rootLayout;
    private DecoratedBarcodeView barcodeView;
    private ImageView closeBtn;
    private ImageView flashBtn;
    private TextView hintView;
    private boolean torchOn = false;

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
        enforceLightSystemBarIcons(); // setContentView 后再次确保状态栏/导航栏图标为白色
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

        // 允许相机预览延伸到挖孔/状态栏区域，像微信扫一扫一样沉浸
        if (Build.VERSION.SDK_INT >= 28) {
            WindowManager.LayoutParams lp = window.getAttributes();
            lp.layoutInDisplayCutoutMode =
                    WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
            window.setAttributes(lp);
        }

        // 禁止 Android 10+ 自动在透明状态栏上叠加半透明遮罩造成色差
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

        enforceLightSystemBarIcons();
    }

    // Android 11+ 使用 WindowInsetsController 清除浅色状态栏标记，保持白色状态栏图标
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

    private GradientDrawable makeCircleBg() {
        GradientDrawable bg = new GradientDrawable();
        bg.setShape(GradientDrawable.OVAL);
        bg.setColor(Color.parseColor("#59000000"));
        return bg;
    }

    private void buildUi() {
        rootLayout = new FrameLayout(this);
        rootLayout.setBackgroundColor(Color.BLACK);
        rootLayout.setLayoutParams(new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
        ));

        // 全屏相机预览：铺满整个屏幕（包括状态栏背后）
        barcodeView = new DecoratedBarcodeView(this);
        barcodeView.setLayoutParams(new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
        ));
        try {
            barcodeView.setStatusText("");
            if (barcodeView.getStatusView() != null) {
                barcodeView.getStatusView().setVisibility(View.GONE);
            }
            // 隐藏 ZXing 自带的取景框和红线，走微信式干净全屏预览
            if (barcodeView.getViewFinder() != null) {
                barcodeView.getViewFinder().setVisibility(View.GONE);
            }
        } catch (Throwable ignored) {
        }
        rootLayout.addView(barcodeView);

        int controlSize = dp(CONTROL_SIZE_DP);
        int iconPad = dp(9);

        // 左上角：半透明圆形 × 关闭
        closeBtn = new ImageView(this);
        closeBtn.setBackground(makeCircleBg());
        closeBtn.setImageDrawable(createCloseXDrawable());
        closeBtn.setScaleType(ImageView.ScaleType.FIT_CENTER);
        closeBtn.setPadding(iconPad, iconPad, iconPad, iconPad);
        closeBtn.setClickable(true);
        closeBtn.setFocusable(true);
        closeBtn.setContentDescription("关闭");
        FrameLayout.LayoutParams closeLp = new FrameLayout.LayoutParams(
                controlSize, controlSize, Gravity.TOP | Gravity.START);
        closeLp.leftMargin = dp(CONTROL_MARGIN_DP);
        closeLp.topMargin = dp(CONTROL_TOP_GAP_DP);
        closeBtn.setLayoutParams(closeLp);
        closeBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                triggerBackByButton();
            }
        });
        rootLayout.addView(closeBtn);

        // 右上角：半透明圆形手电筒开关
        flashBtn = new ImageView(this);
        flashBtn.setBackground(makeCircleBg());
        flashBtn.setImageDrawable(createFlashDrawable(false));
        flashBtn.setScaleType(ImageView.ScaleType.FIT_CENTER);
        flashBtn.setPadding(iconPad, iconPad, iconPad, iconPad);
        flashBtn.setClickable(true);
        flashBtn.setFocusable(true);
        flashBtn.setContentDescription("手电筒");
        FrameLayout.LayoutParams flashLp = new FrameLayout.LayoutParams(
                controlSize, controlSize, Gravity.TOP | Gravity.END);
        flashLp.rightMargin = dp(CONTROL_MARGIN_DP);
        flashLp.topMargin = dp(CONTROL_TOP_GAP_DP);
        flashBtn.setLayoutParams(flashLp);
        flashBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                toggleTorch();
            }
        });
        rootLayout.addView(flashBtn);

        // 底部提示胶囊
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
        hintLp.bottomMargin = dp(HINT_BOTTOM_DP);
        hintView.setLayoutParams(hintLp);
        rootLayout.addView(hintView);

        setContentView(rootLayout);
    }

    private void toggleTorch() {
        torchOn = !torchOn;
        try {
            if (torchOn) {
                barcodeView.setTorchOn();
            } else {
                barcodeView.setTorchOff();
            }
        } catch (Throwable ignored) {
        }
        updateFlashIcon();
    }

    private void updateFlashIcon() {
        if (flashBtn != null) {
            flashBtn.setImageDrawable(createFlashDrawable(torchOn));
            flashBtn.setContentDescription(torchOn ? "关闭手电筒" : "打开手电筒");
        }
    }

    // 干净的白色 × 关闭图标
    private Drawable createCloseXDrawable() {
        final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        paint.setColor(Color.WHITE);
        paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeWidth(dpFloat(2.0f));
        paint.setStrokeCap(Paint.Cap.ROUND);
        final float half = dpFloat(5.2f);
        return new Drawable() {
            @Override
            public void draw(Canvas canvas) {
                Rect b = getBounds();
                float cx = b.exactCenterX();
                float cy = b.exactCenterY();
                canvas.drawLine(cx - half, cy - half, cx + half, cy + half, paint);
                canvas.drawLine(cx + half, cy - half, cx - half, cy + half, paint);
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

    // 手电筒图标：关闭时白色闪电，打开时黄色实心闪电
    private Drawable createFlashDrawable(final boolean on) {
        final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        paint.setStyle(Paint.Style.FILL);
        paint.setColor(on ? Color.parseColor("#FFD60A") : Color.WHITE);
        return new Drawable() {
            private final Path path = new Path();

            @Override
            public void draw(Canvas canvas) {
                Rect b = getBounds();
                float s = Math.min(b.width(), b.height()) / 24f;
                float ox = b.exactCenterX() - 12f * s;
                float oy = b.exactCenterY() - 12f * s;
                path.reset();
                path.moveTo(ox + 13.2f * s, oy + 2.0f * s);
                path.lineTo(ox + 4.6f * s, oy + 13.6f * s);
                path.lineTo(ox + 10.6f * s, oy + 13.6f * s);
                path.lineTo(ox + 9.6f * s, oy + 22.0f * s);
                path.lineTo(ox + 19.4f * s, oy + 9.6f * s);
                path.lineTo(ox + 13.2f * s, oy + 9.6f * s);
                path.close();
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

    private void applyInsetsListener() {
        if (rootLayout == null || closeBtn == null || flashBtn == null || hintView == null) {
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
                            leftInset = Math.max(leftInset, cutout.getSafeInsetLeft());
                            rightInset = Math.max(rightInset, cutout.getSafeInsetRight());
                        }
                    }
                }

                // 顶部按钮避开状态栏 / 挖孔，底部提示避开导航栏
                ViewGroup.LayoutParams clp = closeBtn.getLayoutParams();
                if (clp instanceof FrameLayout.LayoutParams) {
                    FrameLayout.LayoutParams flp = (FrameLayout.LayoutParams) clp;
                    flp.leftMargin = leftInset + dp(CONTROL_MARGIN_DP);
                    flp.topMargin = topInset + dp(CONTROL_TOP_GAP_DP);
                    closeBtn.setLayoutParams(flp);
                }
                ViewGroup.LayoutParams flp2 = flashBtn.getLayoutParams();
                if (flp2 instanceof FrameLayout.LayoutParams) {
                    FrameLayout.LayoutParams f2 = (FrameLayout.LayoutParams) flp2;
                    f2.rightMargin = rightInset + dp(CONTROL_MARGIN_DP);
                    f2.topMargin = topInset + dp(CONTROL_TOP_GAP_DP);
                    flashBtn.setLayoutParams(f2);
                }
                ViewGroup.LayoutParams hlp = hintView.getLayoutParams();
                if (hlp instanceof FrameLayout.LayoutParams) {
                    FrameLayout.LayoutParams h = (FrameLayout.LayoutParams) hlp;
                    h.bottomMargin = bottomInset + dp(HINT_BOTTOM_DP);
                    hintView.setLayoutParams(h);
                }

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
            long duration = Math.max(60L, (long) (220f * remainingRatio)); // 与 220ms 退出转场时长对齐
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
        torchOn = false;
        updateFlashIcon();
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (barcodeView != null) {
            if (torchOn) {
                try {
                    barcodeView.setTorchOff();
                } catch (Throwable ignored) {
                }
            }
            barcodeView.pause();
        }
        torchOn = false;
        updateFlashIcon();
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
