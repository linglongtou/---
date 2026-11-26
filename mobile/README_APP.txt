医药问答系统 · 移动端 APP 接入契约（方案 A）
================================================

一、最小接口（JSON）
1) GET /health
   返回：{"api": true, "mongo": true, "neo4j": true, "model": true, "dict_entities": 32}
2) GET /demo/cases
   返回：{"cases": [{"type": "正常·用药", "question": "风热感冒吃什么药", "expect": "ok"}, ...]}
3) POST /ask
   请求：{"question": "风热感冒吃什么药"}
   返回：answer / status / entity / intent / confidence / evidence / timings

二、最小壳实现（三选一）
- WebView 包装：直接加载 http://<本机IP>:8000/ ，零改造复用网页演示。
- uni-app / Flutter：启动页拉 /health，首页拉 /demo/cases，输入框 POST /ask。
- 原生 HTTP：三接口即可，不需要其它依赖。

三、平台注意
- Android 若用 HTTP 明文，需在 AndroidManifest.xml 设置 android:usesCleartextTraffic="true"。
- iOS 需在 Info.plist 允许本地网络（NSLocalNetworkUsageDescription）。
- 手机与电脑需在同一 Wi-Fi，后端监听 0.0.0.0:8000。

四、验收
APP、PWA、网页三者指向同一个服务实例，同一问句的 answer / evidence / timings 必须一致。
