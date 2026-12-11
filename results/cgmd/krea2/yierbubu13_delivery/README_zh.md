# 一二布布第13轮 · Krea2 二十图复刻交付

每张原图生成 A/B 两个新场景版本，共 20 张。角色与画风以原图为准，场景和动作重新设计。

## 验收状态

- 完成：8/20
- 缺少：ref125_bubble_aquarium、ref125_snow_lantern、ref126_flower_desert、ref126_constellation_train、ref127_firefly_forest、ref127_seashell_phone、ref128_cloud_rainbow、ref128_bubble_rainbow、ref129_sky_submarine、ref129_jungle_river、ref130_winter_cocoa、ref130_space_dreams
- 生成方式：台式机 Krea2 img2img，10 steps，res_multistep，simple，CFG 1.0，shift 3.1，denoise 0.58。
- 交付清理：移除模型偶尔生成的顶部伪对白气泡，再按原尺寸 Lanczos 还原；原始生成图和回执保留在批次目录。

## 二十图耗时与提示词

| 图 | 版本 | 新场景 | 尺寸 | 秒 | 文件 |
|---|---|---|---:|---:|---|
| 121 | A | 雨天门廊：白熊撑透明小伞护住盆栽，棕熊提着黄色雨靴 | 768×1376 | 192.91 | `media/krea2/yierbubu13_delivery/121A_rainy_window.png` |
| 121 | B | 夜晚卧室：白熊把烦恼云装进星光罐，棕熊掖好毯子 | 768×1376 | 40.19 | `media/krea2/yierbubu13_delivery/121B_star_jar.png` |
| 122 | A | 云端咖啡店：白熊接住云朵棉花糖，棕熊扶住小梯子 | 768×1376 | 188.43 | `media/krea2/yierbubu13_delivery/122A_cloud_cafe.png` |
| 122 | B | 月光野餐：两人分享会变成星星的云朵棉花糖 | 768×1376 | 36.40 | `media/krea2/yierbubu13_delivery/122B_moon_picnic.png` |
| 123 | A | 雪林快递：两人拉着礼物雪橇，白熊指向远处木屋 | 848×1264 | 192.57 | `media/krea2/yierbubu13_delivery/123A_snow_sled.png` |
| 123 | B | 春日花园：两人推着花种小车，白熊向瓢虫挥手 | 848×1264 | 40.09 | `media/krea2/yierbubu13_delivery/123B_seed_garden.png` |
| 124 | A | 午夜云朵面包店：白熊抱着面包枕头，棕熊整理云朵床铺 | 848×1264 | 192.35 | `media/krea2/yierbubu13_delivery/124A_cloud_bakery.png` |
| 124 | B | 日出屋顶早餐：两人提着面包枕头和果酱篮 | 848×1264 | 40.10 | `media/krea2/yierbubu13_delivery/124B_rooftop_breakfast.png` |
| 125 | A | 水下扭蛋店：棕熊转动机器，白熊接到装着爱心的泡泡胶囊 | 848×1264 | 待生成 | — |
| 125 | B | 雪夜扭蛋店：两人戴着围巾，接到一盏小灯笼胶囊 | 848×1264 | 待生成 | — |
| 126 | A | 沙漠花海：两人乘草莓小火车穿过开花绿洲 | 848×1264 | 待生成 | — |
| 126 | B | 星空列车：两人趴在窗口看星座、云朵和月亮 | 848×1264 | 待生成 | — |
| 127 | A | 森林月亮充电站：白熊给萤火虫灯充电，棕熊扶着电线 | 768×1376 | 待生成 | — |
| 127 | B | 海边月光充电站：两人给发光贝壳手机充月光 | 768×1376 | 待生成 | — |
| 128 | A | 云端彩虹修补店：白熊缝补彩虹，棕熊拿着彩色线轴 | 848×1264 | 待生成 | — |
| 128 | B | 水下泡泡修补店：两人修补气泡彩虹，身边有小鱼和珊瑚 | 848×1264 | 待生成 | — |
| 129 | A | 天空泡泡潜水艇：两人俯瞰粉彩城市、云朵和彩虹 | 848×1264 | 待生成 | — |
| 129 | B | 丛林河流泡泡潜水艇：两人向青蛙和萤火虫挥手 | 848×1264 | 待生成 | — |
| 130 | A | 冬夜贩卖机：白熊接到暖围巾，棕熊拿着热可可 | 848×1264 | 待生成 | — |
| 130 | B | 空间站贩卖机：两人穿着睡衣接住一颗梦境星星 | 848×1264 | 待生成 | — |

### 121A · 雨天门廊：白熊撑透明小伞护住盆栽，棕熊提着黄色雨靴（已完成 192.91s）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a cozy apartment hallway on a rainy day, the white bear holds a transparent umbrella over a tiny potted flower while the brown bear carries yellow rain boots, puddles reflect the window light; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 121B · 夜晚卧室：白熊把烦恼云装进星光罐，棕熊掖好毯子（已完成 40.19s）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a peaceful bedroom at night, the white bear places a dark worry cloud into a glowing star jar while the brown bear tucks in a soft blanket, moonlight and floating stars; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 122A · 云端咖啡店：白熊接住云朵棉花糖，棕熊扶住小梯子（已完成 188.43s）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a rooftop cloud cafe, the white bear catches a fluffy cloud cotton candy in a paper cup while the brown bear steadies a tiny ladder, pastel sky and birds; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 122B · 月光野餐：两人分享会变成星星的云朵棉花糖（已完成 36.40s）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a moonlit picnic on a hill, the two bears share cloud cotton candy that turns into tiny glowing stars, a checked blanket and warm lantern; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 123A · 雪林快递：两人拉着礼物雪橇，白熊指向远处木屋（已完成 192.57s）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a snowy forest delivery route, the two bears push a tiny sled filled with wrapped gifts, snowflakes and pine trees, one bear points to a distant cabin; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 123B · 春日花园：两人推着花种小车，白熊向瓢虫挥手（已完成 40.09s）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a sunny spring garden delivery, the two bears carry a wheelbarrow of flower seeds and watering cans, seedlings and butterflies, one bear waves to a ladybug; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 124A · 午夜云朵面包店：白熊抱着面包枕头，棕熊整理云朵床铺（已完成 192.35s）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a midnight cloud bakery, the white bear hugs a warm bread pillow while the brown bear arranges soft pillows on a cloud bed, shelves of bread and golden lights; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 124B · 日出屋顶早餐：两人提着面包枕头和果酱篮（已完成 40.10s）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a sunrise rooftop breakfast, the two bears carry a basket of bread pillows and jam, a small table with cups, birds and morning clouds; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 125A · 水下扭蛋店：棕熊转动机器，白熊接到装着爱心的泡泡胶囊（待生成）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a pastel underwater aquarium gacha shop, the brown bear turns the machine crank while the white bear holds a glowing bubble capsule containing a tiny heart, fish and bubbles; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 125B · 雪夜扭蛋店：两人戴着围巾，接到一盏小灯笼胶囊（待生成）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a snowy night gacha shop, the two bears in matching scarves receive a tiny glowing lantern capsule from the machine, warm windows and falling snow; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 126A · 沙漠花海：两人乘草莓小火车穿过开花绿洲（待生成）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a magical desert flower train, the two bears ride a small strawberry train through blooming cactus oasis, butterflies and colorful rocks; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 126B · 星空列车：两人趴在窗口看星座、云朵和月亮（待生成）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a strawberry train traveling through a starry night sky, the two bears lean out of the window toward constellations, clouds and a crescent moon; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 127A · 森林月亮充电站：白熊给萤火虫灯充电，棕熊扶着电线（待生成）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a forest moon charging station, the white bear connects a firefly lantern to a crescent-shaped charger while the brown bear holds a cable, glowing mushrooms and fireflies; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 127B · 海边月光充电站：两人给发光贝壳手机充月光（待生成）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a quiet seaside at night, the two bears charge a glowing shell phone with moonlight, gentle waves, star reflections and a small lantern; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 128A · 云端彩虹修补店：白熊缝补彩虹，棕熊拿着彩色线轴（待生成）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a cloud-top rainbow repair shop, the white bear stitches a small rainbow with a needle while the brown bear holds a spool of colorful thread, birds and soft clouds; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 128B · 水下泡泡修补店：两人修补气泡彩虹，身边有小鱼和珊瑚（待生成）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; an underwater rainbow repair shop inside a bubble, the two bears patch a shimmering bubble rainbow, tiny fish and coral, sparkling water; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 129A · 天空泡泡潜水艇：两人俯瞰粉彩城市、云朵和彩虹（待生成）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a transparent bubble submarine floating above a pastel city, the two bears look out at clouds and rooftops, birds and a rainbow; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 129B · 丛林河流泡泡潜水艇：两人向青蛙和萤火虫挥手（待生成）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a transparent bubble submarine exploring a jungle river, the two bears wave to frogs and fireflies, lush leaves and sparkling water; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 130A · 冬夜贩卖机：白熊接到暖围巾，棕熊拿着热可可（待生成）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a winter night good-night vending machine, the white bear receives a warm scarf while the brown bear holds a cup of cocoa, snow and glowing hearts; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```

### 130B · 空间站贩卖机：两人穿着睡衣接住一颗梦境星星（待生成）

```text
high quality, very aesthetic, cute children's picture-book illustration, single vertical comic panel, exactly two characters, no additional characters, the exact same two characters as the reference image: a small white panda-like bear with round black ears, a black neck scarf, tiny black eyes and pink cheeks, and a small light-brown bear with round ears and yellow cheeks; keep their faces, body proportions, colors and outfits identical to the reference; thick clean outlines, soft pastel colors, gentle shading, warm storybook lighting, charming miniature magical everyday scene; a space station good-night vending machine, the two bears in soft pajamas catch a falling dream star, planets and zero-gravity sparkles; both main characters fully visible, balanced composition, clean background, wordless illustration, no logo, no watermark.
```
