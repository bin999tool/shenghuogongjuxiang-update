# 电视直播网页版

播放页 index.html + 网页管理台 admin.html，数据与电视版共用 channels.json（仓库 bin999tool/shenghuogongjuxiang-update 根目录，经 jsDelivr 读取）。

目标地址（GitHub Pages）：https://bin999tool.github.io/tv/ 与 https://bin999tool.github.io/tv/admin.html
完成方法（需账号浏览器登录，令牌无此权限）：新建公开仓库 tv，把本目录文件原样复制到仓库根目录，Settings → Pages → Source 选 main 分支根目录。文件均为相对引用，复制即用；复制后把 qr.png 换成指向新地址的二维码（segno 生成）。

当前临时地址：https://raw.githack.com/bin999tool/shenghuogongjuxiang-update/main/web/index.html

播放器 hls.js 1.7.4 以本地文件 hls.min.js 随站发布（Apache-2.0 许可，版权归 hls.js 项目）。
