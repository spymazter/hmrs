package org.viio.hrms;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.DownloadManager;
import android.content.ContentValues;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.MediaStore;
import android.util.Base64;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;

public class MainActivity extends Activity {
    private static final int FILE_CHOOSER_REQUEST = 1001;

    private static final String DOWNLOAD_HOOK_JS =
        "(function(){\n" +
        "  if (window.__hrmsAndroidDownloadInstalled) return;\n" +
        "  window.__hrmsAndroidDownloadInstalled = true;\n" +
        "  var origClick = HTMLAnchorElement.prototype.click;\n" +
        "  HTMLAnchorElement.prototype.click = function() {\n" +
        "    try {\n" +
        "      var href = this.href || '';\n" +
        "      var name = this.getAttribute('download');\n" +
        "      if (href.indexOf('blob:') === 0 && name) {\n" +
        "        fetch(href).then(function(r){ return r.blob(); }).then(function(blob){\n" +
        "          var reader = new FileReader();\n" +
        "          reader.onloadend = function(){\n" +
        "            var data = String(reader.result || '');\n" +
        "            var idx = data.indexOf(',');\n" +
        "            var b64 = idx >= 0 ? data.substring(idx + 1) : '';\n" +
        "            window.HRMSAndroid.saveBase64(name, blob.type || 'application/octet-stream', b64);\n" +
        "          };\n" +
        "          reader.readAsDataURL(blob);\n" +
        "        }).catch(function(e){ console.error('download failed', e); });\n" +
        "        return;\n" +
        "      }\n" +
        "    } catch (e) {}\n" +
        "    return origClick.apply(this, arguments);\n" +
        "  };\n" +
        "})();";

    private WebView webView;
    private ProgressBar progress;
    private View errorView;
    private View splashView;
    private TextView errorMessage;
    private boolean splashHidden = false;
    private final Handler cookieFlushHandler = new Handler(Looper.getMainLooper());
    private final Runnable cookieFlushRunnable = new Runnable() {
        @Override
        public void run() {
            try {
                CookieManager.getInstance().flush();
            } catch (Exception ignored) {
            }
            cookieFlushHandler.postDelayed(this, 2000);
        }
    };
    private ValueCallback<Uri[]> filePathCallback;
    private String serverHost;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        webView = findViewById(R.id.webview);
        progress = findViewById(R.id.progress);
        errorView = findViewById(R.id.error_view);
        splashView = findViewById(R.id.splash_view);
        errorMessage = findViewById(R.id.error_message);
        webView.setAlpha(0f);

        String startUrl = getString(R.string.default_server_url);
        serverHost = Uri.parse(startUrl).getHost();

        if ((getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0) {
            WebView.setWebContentsDebuggingEnabled(true);
        }

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setAllowContentAccess(true);
        settings.setAllowFileAccess(true);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        settings.setUserAgentString(settings.getUserAgentString() + " HRMSAndroid/1.0");

        CookieManager cookieManager = CookieManager.getInstance();
        cookieManager.setAcceptCookie(true);
        cookieManager.setAcceptThirdPartyCookies(webView, true);

        webView.addJavascriptInterface(new DownloadBridge(), "HRMSAndroid");
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase();
                if ("http".equals(scheme) || "https".equals(scheme)) {
                    String host = uri.getHost();
                    if (serverHost != null && serverHost.equalsIgnoreCase(host)) {
                        return false;
                    }
                }
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                } catch (Exception ignored) {
                }
                return true;
            }

            @Override
            public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
                errorView.setVisibility(View.GONE);
                progress.setVisibility(View.VISIBLE);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                progress.setProgress(100);
                progress.setVisibility(View.GONE);
                view.evaluateJavascript(DOWNLOAD_HOOK_JS, null);
                hideSplash();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request != null && request.isForMainFrame()) {
                    hideSplash();
                    showError(error != null ? String.valueOf(error.getDescription()) : null);
                }
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                progress.setProgress(newProgress);
                progress.setVisibility(newProgress >= 100 ? View.GONE : View.VISIBLE);
            }

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (filePathCallback != null) {
                    filePathCallback.onReceiveValue(null);
                }
                filePathCallback = callback;
                Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("*/*");
                if (params != null && params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE) {
                    intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                }
                try {
                    startActivityForResult(Intent.createChooser(intent, getString(R.string.chooser_title)), FILE_CHOOSER_REQUEST);
                } catch (Exception e) {
                    filePathCallback = null;
                    callback.onReceiveValue(null);
                    Toast.makeText(MainActivity.this, "No file picker available", Toast.LENGTH_SHORT).show();
                }
                return true;
            }
        });

        webView.setDownloadListener(new android.webkit.DownloadListener() {
            @Override
            public void onDownloadStart(String url, String userAgent, String contentDisposition, String mimetype, long contentLength) {
                if (url == null || url.startsWith("blob:") || url.startsWith("data:")) {
                    return;
                }
                try {
                    DownloadManager.Request request = new DownloadManager.Request(Uri.parse(url));
                    request.addRequestHeader("User-Agent", userAgent);
                    String cookie = CookieManager.getInstance().getCookie(url);
                    if (cookie != null) {
                        request.addRequestHeader("Cookie", cookie);
                    }
                    String filename = URLUtil.guessFileName(url, contentDisposition, mimetype);
                    request.setTitle(filename);
                    request.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                    request.setDestinationInExternalFilesDir(MainActivity.this, Environment.DIRECTORY_DOWNLOADS, filename);
                    DownloadManager manager = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
                    manager.enqueue(request);
                    Toast.makeText(MainActivity.this, "Download started", Toast.LENGTH_SHORT).show();
                } catch (Exception e) {
                    Toast.makeText(MainActivity.this, "Download failed", Toast.LENGTH_SHORT).show();
                }
            }
        });

        Button retry = findViewById(R.id.retry_button);
        retry.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                errorView.setVisibility(View.GONE);
                String current = webView.getUrl();
                if (current == null || current.isEmpty()) current = startUrl;
                webView.loadUrl(current);
            }
        });

        if (savedInstanceState != null) {
            webView.restoreState(savedInstanceState);
        } else {
            webView.loadUrl(startUrl);
        }
        webView.postDelayed(new Runnable() {
            @Override
            public void run() {
                if (!isFinishing()) {
                    hideSplash();
                }
            }
        }, 12000);
    }

    private void hideSplash() {
        if (splashHidden) return;
        splashHidden = true;
        if (splashView != null) {
            splashView.animate()
                .alpha(0f)
                .setDuration(450)
                .withEndAction(new Runnable() {
                    @Override
                    public void run() {
                        splashView.setVisibility(View.GONE);
                    }
                })
                .start();
        }
        if (webView != null) {
            webView.animate().alpha(1f).setDuration(450).start();
        }
    }

    private void showError(String detail) {
        progress.setVisibility(View.GONE);
        errorMessage.setText(detail == null || detail.trim().isEmpty()
            ? getString(R.string.offline_message)
            : detail);
        errorView.setVisibility(View.VISIBLE);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != FILE_CHOOSER_REQUEST) return;
        if (filePathCallback == null) return;

        Uri[] results = null;
        if (resultCode == Activity.RESULT_OK && data != null) {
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
        filePathCallback.onReceiveValue(results);
        filePathCallback = null;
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
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        if (webView != null) {
            webView.saveState(outState);
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        cookieFlushHandler.removeCallbacks(cookieFlushRunnable);
        cookieFlushHandler.post(cookieFlushRunnable);
    }

    @Override
    protected void onPause() {
        cookieFlushHandler.removeCallbacks(cookieFlushRunnable);
        CookieManager.getInstance().flush();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        cookieFlushHandler.removeCallbacks(cookieFlushRunnable);
        CookieManager.getInstance().flush();
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }

    private class DownloadBridge {
        @JavascriptInterface
        public void saveBase64(final String filename, final String mimeType, final String base64) {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    try {
                        byte[] bytes = Base64.decode(base64, Base64.DEFAULT);
                        saveDownloadedFile(filename, mimeType, bytes);
                    } catch (final Exception e) {
                        runOnUiThread(new Runnable() {
                            @Override
                            public void run() {
                                Toast.makeText(
                                    MainActivity.this,
                                    "Download failed: " + e.getMessage(),
                                    Toast.LENGTH_LONG
                                ).show();
                            }
                        });
                    }
                }
            }).start();
        }
    }

    private void saveDownloadedFile(String filename, String mimeType, byte[] bytes) throws Exception {
        String safeName = new File(filename == null ? "download" : filename).getName();
        if (safeName.trim().isEmpty()) safeName = "download";
        String mime = (mimeType == null || mimeType.trim().isEmpty())
            ? "application/octet-stream" : mimeType;
        String location;

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ContentValues values = new ContentValues();
            values.put(MediaStore.Downloads.DISPLAY_NAME, safeName);
            values.put(MediaStore.Downloads.MIME_TYPE, mime);
            values.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/HRMS");
            values.put(MediaStore.Downloads.IS_PENDING, 1);
            Uri uri = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
            if (uri == null) throw new Exception("Could not create download");
            try (OutputStream out = getContentResolver().openOutputStream(uri)) {
                if (out == null) throw new Exception("Could not open download");
                out.write(bytes);
            }
            values.clear();
            values.put(MediaStore.Downloads.IS_PENDING, 0);
            getContentResolver().update(uri, values, null, null);
            location = Environment.DIRECTORY_DOWNLOADS + "/HRMS/" + safeName;
        } else {
            File dir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
            if (dir == null) dir = getFilesDir();
            if (!dir.exists()) dir.mkdirs();
            File file = new File(dir, safeName);
            try (FileOutputStream out = new FileOutputStream(file)) {
                out.write(bytes);
            }
            location = file.getAbsolutePath();
        }

        final String where = location;
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                Toast.makeText(
                    MainActivity.this,
                    "Saved to " + where,
                    Toast.LENGTH_LONG
                ).show();
            }
        });
    }
}
