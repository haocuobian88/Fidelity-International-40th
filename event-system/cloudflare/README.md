# Cloudflare 正式版

網址：https://fidelity-academy-event.haocuobian88.workers.dev

獨立 Worker `fidelity-academy-event`；獨立 R2 `fidelity-academy-event-photos`；SQLite-backed Durable Object `AcademyEvent` 保存名單、選票、抽獎與操作紀錄。所有API以單一物件序列化交易、單筆保存完整活動狀態，避免雙票部分成功或併發重複抽獎。與 `una-wedding-albums` 資源分離。

前端為 ../public；Workers 後端 worker.mjs，保留原本Python本機版 server.py。正式雲端不是執行Python HTTP Server，也不使用本機SQLite檔。

部署：使用既有Cloudflare帳號，`wrangler deploy`。`ADMIN_PASSWORD`由Cloudflare Secret管理，至少16字元，不可提交。初始化bootstrap為一次性、已完成104人遷移後撤除憑證；重部署不會重新匯入或清除資料。

私人遷移資料、投票碼、管理憑證留在 ../.data/deployment（Git忽略）。請勿將正式資料放到public或GitHub。

投票階段由主辦後台開啟；2027-01-08 20:00 +08:00截止。照片經前端JPEG轉換，後端驗證尺寸與格式並去除JPEG個人metadata，存R2後待審。抽獎只取已簽到且無「無抽獎」註記者；加碼重置保留歷史。

測試：`node test-worker.mjs`（模擬Cloudflare持久化介面，檢查資料與API合約，非瀏覽器驗收）。發布後另以HTTPS確認登入／權限／正式人數／照片／QR。實際手機及平板操作與動畫畫面仍需現場驗收。

備份：SQLite-backed Durable Objects支援平台資料恢復，另應由主辦安排定期私密匯出與保留期限。不要以程式碼儲存庫代替正式資料備份。
