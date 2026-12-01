# TripMind · 小七移动端

`mobile-app/` 提供 iOS 和 Android 原生客户端，使用 React Native 0.86.2、TypeScript 和 Hermes，连接同仓库的 FastAPI 后端。

## 已实现

- 登录/注册、Bearer Token 安全存储和 401 统一退出。
- “规划 / 行程 / 我的”三入口，以及沉浸式对话、地图详情和行程编辑页。
- Planning Brief、连续 SSE、事件序号、`Last-Event-ID`、指数退避和前后台恢复。
- 一行式“深度思考”状态，运行中展开、完成后收起，支持手动切换。
- 全屏高德地图 + 三段式 Bottom Sheet；Marker、日期、地点联动。
- 行程排序、改时间、删除、添加、替换、路线优化、撤销/重做及失败回滚。
- 画像记忆新增、修改、删除和候选记忆确认/拒绝。
- 服务端不可用时的本地演示模式，数据写入 MMKV。
- Android Kotlin 与 iOS Objective-C++/Swift 的 `QZAMapView` Fabric 原生组件。

## 目录

```text
src/api/          OpenAPI 生成类型
src/data/         演示数据
src/native/       QZAMapView TypeScript Codegen 规范与包装
src/navigation/   Native Stack / Bottom Tabs
src/screens/      登录、规划、行程地图、编辑、画像
src/services/     API、SSE、安全存储、领域适配
src/store/        Zustand 本地会话状态
android/.../map/  高德 Android SDK Fabric 实现
ios/Qingzhou/     高德 iOS SDK Fabric 实现
.maestro/         核心端到端流程
```

## 本地环境

使用 Node.js 22.11 或更新版本。Android 构建需要 JDK 17 和 Android Studio/SDK，iOS 构建需要 macOS、Xcode 和 CocoaPods。

```bash
cd mobile-app
npm ci
npm run doctor
```

Android 最低 API 为 26。原生应用沿用 `com.qingzhou.travel` 包标识，便于现有安装、系统存储和高德 Key 绑定继续使用。Android 调试包使用本机 Android SDK 生成的调试签名，首次配置高德时可运行 `./gradlew signingReport`（Windows 使用 `gradlew.bat signingReport`）查看 SHA-1。发布包需要单独签名。

## 高德 Key

Key 必须在高德控制台分别绑定 Android 包名/签名和 iOS Bundle ID。不要把真实 Key 提交到仓库，也不要放进聊天记录。

Android：

```bash
cp android/local.properties.example android/local.properties
# 填写 sdk.dir 和 AMAP_ANDROID_KEY
```

iOS：

```bash
cp ios/Config/Secrets.xcconfig.example ios/Config/Secrets.xcconfig
# 填写 AMAP_IOS_KEY
```

未配置 Key 时，地图区域会明确提示并显示静态路线预览；行程内容仍可浏览。原生组件在创建地图前调用高德隐私合规 API，仅申请“使用 App 时定位”，拒绝权限不会影响路线浏览。

## 运行

开发环境通过 Metro 主机连接后端的 `8765` 端口，与网页使用同一个服务。发布前在 `src/services/api.ts` 的 `releaseApiUrl` 填入自己的 HTTPS API 地址。

```bash
# 仓库根目录启动 FastAPI
python run.py

# mobile-app 目录
npm start
npm run android

# iOS 首次或依赖变化后
bundle install
cd ios && bundle exec pod install && cd ..
npm run ios
```

默认 Pod 安装不链接高德厂商二进制，因此 Apple Silicon 模拟器可直接运行并显示静态路线预览。真机或发布构建需要高德地图时执行：

```bash
cd ios
QINGZHOU_ENABLE_AMAP=1 bundle exec pod install
cd ..
```

## 合约与验证

```bash
# 先激活项目 Python 虚拟环境
npm run generate:api   # 从当前 FastAPI 端点生成 TypeScript 类型
npm run typecheck
npm run lint
npm test
npm run bundle:check
```

Maestro 流程位于 `.maestro/`，在已启动的模拟器或真机上执行：

```bash
maestro test .maestro
```

CI 位于仓库根目录 `.github/workflows/mobile-ci.yml`，覆盖 API 类型漂移、JS 检查、Android Debug 和 iOS Simulator 构建。正式发布前还需要配置高德商业授权、隐私政策第三方 SDK 清单、Android Release Keystore 与 Apple Developer 签名。

## 当前边界

首版不包含逐向导航、离线地图、后台持续定位、语音识别、社交分享和商店正式签名。POI 与步行路线继续由服务端调用高德 Web Service，客户端只接收 GCJ-02 坐标并绘制，避免暴露 Web Service Key。
