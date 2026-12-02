# 国内足迹地图

全国图包含 34 个省级地区。城市目录包含 393 个可点亮单位，包括地级市、自治州、地区、盟、源数据单列的省直辖县级单位，以及台湾的 22 个县市。北京、天津、上海、重庆、香港和澳门各作为一个到访单位。每个地区的完整清单、名称、稳定标识与归属见同目录的 catalog.json。

省市边界采用 [cn-atlas 0.1.2](https://github.com/BarbarossaWang/cn-atlas/tree/4169990b5b1944ed9402aaea73c658113d9b65fd)（Amll，ISC）。数据来自 [shengshixian.com](https://github.com/ruiduobao/shengshixian.com) 的 2023 版，MIT 声明随附于 LICENSE-shengshixian.txt。

台湾县市轮廓采用 [taiwan-atlas 2021.9.20](https://github.com/dkaoster/taiwan-atlas)，MIT 声明随附于 LICENSE-taiwan-atlas.txt。县市标识使用 tw- 加来源代码，显示名转为简体，目录保留来源名称用于搜索。

将对应版本的两个 npm 压缩包依次传给 scripts/build_footprint_maps.py 可重建目录及各省地图。脚本核对压缩包 SHA-256 并将轮廓投影为 SVG 路径。浏览器按当前地图层级加载，运行时使用项目内的静态文件。
