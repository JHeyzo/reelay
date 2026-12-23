# YYSUB Cookie 抓取助手（Chrome 扩展）

由于 `www.yysub.cc` 的会话 Cookie（`PHPSESSID`）带有 `HttpOnly` 标记，网页控制台执行 `document.cookie` 无法读全。本扩展通过 Chrome 官方 `chrome.cookies` API 在本地读取完整 Cookie，一键复制给 Reelay 使用。

## 安装步骤（30 秒）

1. 打开 Chrome（或 Edge / Brave），地址栏输入 `chrome://extensions/`
2. 打开右上角 **开发者模式**
3. 点击 **加载已解压的扩展程序**，选择本目录 `tools/yysub-cookie-helper`

## 使用方法

1. 在浏览器中登录 `https://www.yysub.cc/`（确认能打开任意资源的「点击查看链接」页）
2. 点击浏览器右上角的 **YYSUB Cookie 抓取助手** 图标
3. 确认状态显示 `已登录 · uid=xxxx`，点击 **一键复制 Cookie** 即可粘贴到 Reelay
