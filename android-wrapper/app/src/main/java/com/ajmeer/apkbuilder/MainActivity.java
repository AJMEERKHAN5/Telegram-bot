
package com.ajmeer.apkbuilder;

import android.app.Activity;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.webkit.WebSettings;
import android.webkit.WebChromeClient;
import android.widget.FrameLayout;
import android.widget.TextView;

public class MainActivity extends Activity {

    private WebView webView;

    // Optional: Put your hosted PHP website URL here.
    // Leave empty to load the bundled HTML website.
    private static final String WEBSITE_URL = "";

    // Brand watermark: a small badge shown above the WebView
    // in every app built by the AJMEER KHAN APK builder —
    // bundled-website apps and hosted-URL apps alike.
    private static final String WATERMARK_TEXT =
        "AJMEER KHAN APK BUILD";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        webView = new WebView(this);

        FrameLayout root = new FrameLayout(this);
        root.addView(
            webView,
            new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
            )
        );
        root.addView(createWatermarkBadge());
        setContentView(root);

        WebSettings settings = webView.getSettings();

        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setAllowContentAccess(false);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);

        webView.setWebViewClient(new WebViewClient());
        webView.setWebChromeClient(new WebChromeClient());

        if (WEBSITE_URL.startsWith("https://")) {
            webView.loadUrl(WEBSITE_URL);
        } else {
            webView.loadUrl(
                "file:///android_asset/www/index.html"
            );
        }
    }

    /**
     * The watermark badge: a small pill in the bottom-end
     * corner, floating above the WebView. Semi-transparent
     * dark background with a thin gold outline and bold gold
     * lettering (the AJMEER KHAN brand colours) — clearly
     * visible on light and dark pages alike, yet small enough
     * to never get in the way. It is not clickable, so it can
     * never steal a touch from the page underneath.
     */
    private View createWatermarkBadge() {
        float density =
            getResources().getDisplayMetrics().density;

        TextView badge = new TextView(this);
        badge.setText(WATERMARK_TEXT);
        badge.setTextColor(Color.rgb(212, 175, 55));
        badge.setTextSize(10);
        badge.setTypeface(Typeface.DEFAULT_BOLD);
        badge.setSingleLine(true);

        int padH = Math.round(9 * density);
        int padV = Math.round(4 * density);
        badge.setPadding(padH, padV, padH, padV);

        GradientDrawable background = new GradientDrawable();
        background.setShape(GradientDrawable.RECTANGLE);
        background.setCornerRadius(999 * density);
        background.setColor(Color.argb(178, 10, 10, 10));
        background.setStroke(
            Math.max(1, Math.round(density)),
            Color.argb(170, 212, 175, 55)
        );
        badge.setBackground(background);

        badge.setClickable(false);
        badge.setFocusable(false);

        FrameLayout.LayoutParams params =
            new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            );
        params.gravity = Gravity.BOTTOM | Gravity.END;
        int margin = Math.round(10 * density);
        params.setMargins(margin, margin, margin, margin);
        badge.setLayoutParams(params);

        return badge;
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.destroy();
        }

        super.onDestroy();
    }
}
