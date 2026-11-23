# 海拓（Haitoro）品牌图标

海拓是 Haitoro 的中文名。现用图标由薄荷青顶面、亮蓝左面和青柠右面组成。魔方占据画布高度约九成，外缘、三面间隙、裙形镂空和另一侧的几何缺口均为透明。

- `haitoro-icon-source.png` 是用户选定的紫橙原图。
- `haitoro-icon-transparent.png` 是紫橙版的透明母版。
- `haitoro-icon-blue-lime.png` 是带深海蓝底板的蓝绿版。
- `haitoro-icon-graphite.png` 是带石墨灰底板的蓝绿版。
- `haitoro-mark-transparent.png` 是冰蓝顶面的透明魔方版。
- `haitoro-mark-apricot.png` 是杏橙顶面的透明魔方版。
- `haitoro-mark-mint.png` 是现用的薄荷青顶面母版，由用户选定的图标裁去外围透明留白得到。
- 两个前端的 `public/brand-icon.png`、`public/favicon.png`、`public/apple-touch-icon.png` 分别为 512、32、180 像素，均由现用母版等比导出。

透明魔方版使用内置 ImageGen 编辑蓝绿版。编辑提示要求移除深蓝圆角底板、保留三个色面及原有轮廓，将缝隙和镂空处理为透明，并等比放大居中的魔方。输出后裁去多余的外围留白，再导出各尺寸。

更新图标时同步替换两个前端的三份静态资源，并更新图标 URL 的版本标记。
