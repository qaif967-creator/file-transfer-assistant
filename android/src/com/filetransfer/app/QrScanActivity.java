package com.filetransfer.app;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.view.Window;
import android.view.WindowManager;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

import com.google.zxing.BarcodeFormat;
import com.google.zxing.ResultPoint;
import com.journeyapps.barcodescanner.BarcodeCallback;
import com.journeyapps.barcodescanner.BarcodeResult;
import com.journeyapps.barcodescanner.DefaultDecoderFactory;
import com.journeyapps.barcodescanner.DecoratedBarcodeView;

import java.util.Collections;
import java.util.List;

/**
 * 扫码连接页：自己画界面（顶栏 + 方形取景框 + 一行提示），只借 zxing 的识别引擎。
 * 扫到结果通过 SCAN_RESULT 回传给 MainActivity。
 */
public class QrScanActivity extends Activity {

    public static final String SCAN_RESULT = "SCAN_RESULT";

    private DecoratedBarcodeView barcodeView;
    private final java.util.concurrent.atomic.AtomicBoolean done = new java.util.concurrent.atomic.AtomicBoolean(false);

    private int dp(float v) {
        return (int) (v * getResources().getDisplayMetrics().density + 0.5f);
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        requestWindowFeature(Window.FEATURE_NO_TITLE);
        getWindow().setFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN,
                WindowManager.LayoutParams.FLAG_FULLSCREEN);

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(0xFF111418);

        // 取景控件铺满，只认二维码（条形码之类的一律不理）
        barcodeView = new DecoratedBarcodeView(this);
        barcodeView.setDecoderFactory(new DefaultDecoderFactory(
                Collections.singletonList(BarcodeFormat.QR_CODE)));
        root.addView(barcodeView, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));

        // 顶栏：返回键 + 标题，压在取景画面上
        LinearLayout top = new LinearLayout(this);
        top.setOrientation(LinearLayout.HORIZONTAL);
        top.setGravity(Gravity.CENTER_VERTICAL);
        top.setPadding(dp(6), dp(10), dp(16), dp(10));
        top.setBackgroundColor(0x66000000);
        TextView back = new TextView(this);
        back.setText("‹ 返回");
        back.setTextSize(17);
        back.setTextColor(0xFFFFFFFF);
        back.setPadding(dp(10), dp(6), dp(10), dp(6));
        back.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                finish();
            }
        });
        top.addView(back);
        TextView title = new TextView(this);
        title.setText("扫一扫");
        title.setTextSize(17);
        title.setTextColor(0xFFFFFFFF);
        title.setPadding(dp(10), 0, 0, 0);
        top.addView(title);
        FrameLayout.LayoutParams tlp = new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.WRAP_CONTENT);
        tlp.topMargin = dp(24);
        root.addView(top, tlp);

        // 底部提示
        TextView hint = new TextView(this);
        hint.setText("对准电脑上的二维码即可连接");
        hint.setTextSize(14);
        hint.setTextColor(0xCCFFFFFF);
        hint.setGravity(Gravity.CENTER);
        hint.setBackgroundColor(0x33000000);
        hint.setPadding(dp(16), dp(12), dp(16), dp(12));
        FrameLayout.LayoutParams hlp = new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.WRAP_CONTENT);
        hlp.gravity = Gravity.BOTTOM;
        hlp.bottomMargin = dp(40);
        root.addView(hint, hlp);

        setContentView(root);
    }

    private final BarcodeCallback callback = new BarcodeCallback() {
        @Override
        public void barcodeResult(BarcodeResult result) {
            // compareAndSet 保证即使识别线程连续吐出两个结果，也只有第一个能走到 finish()
            if (!done.compareAndSet(false, true) || result == null || result.getText() == null) {
                return;
            }
            Intent data = new Intent();
            data.putExtra(SCAN_RESULT, result.getText());
            setResult(RESULT_OK, data);
            finish();
        }

        @Override
        public void possibleResultPoints(List<ResultPoint> resultPoints) {
        }
    };

    @Override
    protected void onResume() {
        super.onResume();
        if (barcodeView != null) {
            barcodeView.resume();
            // decodeSingle 内部会先清掉旧回调再登记新的，所以亮屏恢复时重复调用也只会有一个回调在岗
            if (!done.get()) {
                barcodeView.decodeSingle(callback);
            }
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
        // 页面被系统回收时彻底放开摄像头，避免别的应用打不开相机
        if (barcodeView != null) {
            barcodeView.pause();
            barcodeView = null;
        }
        super.onDestroy();
    }
}
