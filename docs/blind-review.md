# 离线图面盲评

适用于已通过本地对比验收的 HER + Raman、动力学 + DSF 组合图。过程分为出题、独立评阅和本地揭盲。所有文件都留在本机，程序不发送问卷。

## 出题

在项目根目录执行。下例从默认路径中取最近一批结果。已有指定运行目录时将 $run 直接设置为含 summary.json 的文件夹。

~~~powershell
npm run bench
$run = (Get-ChildItem ./dist/comparisons -Directory | Sort-Object Name -Descending | Select-Object -First 1).FullName
npm run blind -- create "$run" --reviewers 3
~~~

可用 --output 指定新目录。默认创建本次运行目录下的 blind-review，不覆盖已有目录。每批 1 至 30 份问卷，默认 1 份。也可直接用项目 Python 运行 scripts/blind_review.py，参数从 create 或 reveal 开始。

- 只给每位评阅者一份独立的 send/review-01.html、send/review-02.html 等文件。每份只接收一张正式答卷。
- private/key.json 保存问卷编号与真实图源的对应关系。不要分享该文件、原对比报告或运行目录。组织者能通过文件分发记录对应到个人，若需匿名收集，请另行安排匿名分发和回收。
- 脚本核对各题验收状态和首轮两张 PNG 的 SHA-256，去除文件元数据、用白底补齐渲染器造成的微小画布差异，不缩放原始像素。每份问卷独立打乱题序，每题随机安排两组位置。同一批问卷内，每题两组出现在左侧的次数最多相差一次。
- 页面隐藏文件名、生成软件、运行速度和分组。图中原有的样品标识和图形风格仍可见，评阅前请核对是否适合分享。熟悉两组画风的人仍可能识别来源。自备数据的来源由组织者确认，标识为自备数据不代表已复现原评测。

## 评阅

用浏览器打开单个 HTML 文件。无需安装插件或登录。点击图片可以查看原始大小，按 Esc 关闭。每题评价科学表达、标注可读、遮挡与裁切、交付质量四项。可选图 1 更好、图 2 更好、相当、无法判断。核对值来自本次运行的计算结果，只供检查图中可见的表达。不能凭图面判定方法正确性、原始测量真实性、矢量可编辑性或完成速度。

使用「保存草稿」下载草稿，稍后在同一份问卷点击「继续草稿」载入。填完所有项目后点击「导出评阅记录」，交回以 review- 开头的 JSON。备注不要写入身份信息。页面不自动保存，关闭前需导出或保存。

## 揭盲

将正式答卷放到单独的 replies 目录。收齐后可用以下 PowerShell 命令揭盲。每次统计应传入需要汇总的全部正式答卷。

~~~powershell
$deck = Join-Path $run 'blind-review'
$records = @(Get-ChildItem ./replies/review-*.json -File | Select-Object -ExpandProperty FullName)
npm run blind -- reveal "$deck/private/key.json" @records --output "$deck/private/tally.json"
~~~

汇总逐题逐项列出 Matplotlib 对照、插件、相当、无法判断的票数和备注，另列出生成和回收份数。草稿、漏答、无效选项、同份重复答卷和其他批次的答卷会被拒绝。输出文件已存在时请另选名称。这些校验用于防止错配和重复计票，不核验填写者身份或防止人为改写答卷。票数只代表本批图件的图面评价，不换算为原评测分数。
