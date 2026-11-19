移动端 APP 接入契约（方案 B）

后端统一监听 0.0.0.0:8000，手机与电脑在同一 Wi-Fi，用 http://<本机IP>:8000 访问。

只需三个接口：

1) GET /health
   返回 qdrant / embedding / llm_api 三段状态，用于 App 启动时显示“服务可用”。

2) GET /demo/cases
   返回演示问句数组，用于首页快捷按钮。

3) POST /ask
   请求体：{"question": "风热感冒吃什么药"}
   返回：{"status": "ok|empty|clarify|safety|api_error", "answer": "...", "evidence": [...], "timings": {...}}

最小请求示例（Flutter）：

final base = 'http://<本机IP>:8000';
final health = await http.get(Uri.parse('$base/health'));
final cases = await http.get(Uri.parse('$base/demo/cases'));
final ans = await http.post(Uri.parse('$base/ask'),
  headers: {'Content-Type': 'application/json'},
  body: jsonEncode({'question': '风热感冒吃什么药'}));

注意事项：
- Android 需允许 HTTP 明文（android:usesCleartextTraffic="true"）。
- iOS 需在 Info.plist 允许本地网络访问。
- App 与网页指向同一服务实例，同一问句结果必须一致。
