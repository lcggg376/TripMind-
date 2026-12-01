# TripMind · 小七宣传素材

本目录包含 6 张 1080 × 1440 的小红书轮播图和一份 24 秒、6 场景的动画源文件。素材围绕现有网页端的对话规划、攻略参考、逐段交通和行程管理功能制作。

## 导出图片

在本目录使用 Node.js 安装渲染依赖并导出：

```bash
npm ci
npx playwright install chromium
npm run export:stills
node scripts/inspect-layout.cjs
node scripts/audit-timeline.cjs
```

可通过环境变量 `TRIPMIND_CHROMIUM` 指定浏览器可执行文件。图片输出在 `output/`，六张分别是「旅程开始」「旅行偏好」「攻略参考」「交通详情」「行程管理」「一起出发」。

## 动画源文件

`index.html` 包含 6 个场景以及 GSAP 暂停时间线。访问 `?poster=1` 至 `?poster=6` 可查看各张静态画面。动画渲染需要能够加载 GSAP 的环境。

[查看六张成图](output/)
