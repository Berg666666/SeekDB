"""生成智能图书馆实验的 24 本书素材库。

版本元数据与封面来源：collected_raw.json（公开豆瓣读书页面）。
简介与主题词：为课程语义检索人工改写，不复制网页长简介。
馆藏数量与状态：仅为实验虚构数据，不代表现实图书馆。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import time
from datetime import date
from pathlib import Path

import requests
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "book_library"
COVERS = OUT / "covers"

# 顺序与 ISBN_LIST 一致；作者、译者、主题词及简介经过人工整理。
BOOKS = [
    dict(isbn="9787536692930", title="三体", authors=[("刘慈欣", "中国")], translators=[], category="科幻小说", price=23.00,
         topics=["外星文明", "红岸工程", "基础科学", "文明冲突", "宇宙探索"],
         description="从特殊年代的红岸工程切入，讲述地球文明首次接触三体文明后引发的科学危机与思想分化。作品把物理学、宇宙尺度和人类选择结合起来，适合检索外星接触、科技封锁与文明生存主题。"),
    dict(isbn="9787536693968", title="三体2：黑暗森林", authors=[("刘慈欣", "中国")], translators=[], category="科幻小说", price=32.00,
         topics=["黑暗森林", "面壁计划", "宇宙社会学", "战略威慑", "人工智能"],
         description="面对三体舰队与智子监控，人类启动面壁计划，罗辑从宇宙社会学推导出黑暗森林法则。故事讨论猜疑链、技术爆炸、战略威慑和文明博弈，也涉及未来智能技术与社会组织。"),
    dict(isbn="9787229030933", title="三体3：死神永生", authors=[("刘慈欣", "中国")], translators=[], category="科幻小说", price=38.00,
         topics=["曲率驱动", "降维打击", "星际航行", "宇宙终点", "科技伦理"],
         description="程心与云天明的故事贯穿威慑失败、星际逃亡和宇宙终极命运。曲率驱动、黑域与降维打击等设定呈现技术选择的代价，适合讨论未来科技、人工智能时代的责任与文明延续。"),
    dict(isbn="9787536493759", title="流浪地球", authors=[("刘慈欣", "中国")], translators=[], category="科幻小说", price=68.00,
         topics=["太阳危机", "行星发动机", "人类共同体", "科学想象", "短篇科幻"],
         description="刘慈欣中短篇科幻小说集。同名作品设想太阳灾变前人类建造行星发动机、带着地球寻找新家园，其他故事也关注科学发现、工程壮举、乡村教育与普通人在宇宙中的位置。"),
    dict(isbn="9787506365437", title="活着", authors=[("余华", "中国")], translators=[], category="中国文学", price=28.00,
         topics=["生命韧性", "家庭亲情", "时代变迁", "苦难", "乡村生活"],
         description="以福贵一家的命运为主线，在个人与家庭的悲欢离合中呈现时代变迁。语言朴素克制，重点不是渲染苦难，而是表现普通人在失去之后仍然维持生活、亲情与尊严的力量。"),
    dict(isbn="9787020090006", title="围城", authors=[("钱钟书", "中国")], translators=[], category="中国文学", price=39.00,
         topics=["知识分子", "婚姻", "讽刺小说", "留学", "人生困境"],
         description="围绕方鸿渐回国后的求职、爱情与婚姻展开，以机智幽默的语言观察知识分子的自我矛盾。‘围城’既指婚姻关系，也象征人在职业、身份和理想之间进退两难的处境。"),
    dict(isbn="9787530216781", title="平凡的世界", authors=[("路遥", "中国")], translators=[], category="中国文学", price=108.00,
         topics=["城乡变迁", "青年奋斗", "劳动", "理想", "家庭"],
         description="以孙少安、孙少平兄弟为中心，描绘社会转型时期乡村与城市青年的劳动、爱情和理想。人物在贫困与机会之间作出选择，展现平凡生活中改变命运的愿望和坚韧精神。"),
    dict(isbn="9787020002207", title="红楼梦（下）", authors=[("曹雪芹", "中国"), ("高鹗", "中国")], translators=[], category="中国文学", price=None,
         topics=["古典小说", "家族兴衰", "宝黛爱情", "社会风俗", "悲剧"],
         description="中国古典小说《红楼梦》的下册，继续展开贾府由盛转衰及宝玉、黛玉等人的命运。作品通过家族日常、诗词礼俗和人物关系，呈现传统社会结构与青春理想的破灭。"),
    dict(isbn="9787544253994", title="百年孤独", authors=[("加西亚·马尔克斯", "哥伦比亚")], translators=["范晔"], category="外国文学", price=39.50,
         topics=["魔幻现实主义", "家族史诗", "孤独", "拉丁美洲", "时间与记忆"],
         description="讲述布恩迪亚家族多代人在马孔多小镇的兴衰，将神话、历史与日常生活交织在一起。反复出现的名字和命运构成循环，讨论孤独、记忆、战争以及拉丁美洲社会的变迁。"),
    dict(isbn="9787508647357", title="人类简史：从动物到上帝", authors=[("尤瓦尔·赫拉利", "以色列")], translators=["林俊宏"], category="历史", price=68.00,
         topics=["认知革命", "农业革命", "科学革命", "人类演化", "共同想象"],
         description="从认知革命、农业革命到科学革命梳理智人历史，讨论货币、国家、宗教和公司等共同想象如何促成大规模合作，并反思资本主义、帝国与科技怎样改变人类和其他生物。"),
    dict(isbn="9787508672069", title="未来简史：从智人到神人", authors=[("尤瓦尔·赫拉利", "以色列")], translators=["林俊宏"], category="历史", price=None,
         topics=["人工智能", "数据主义", "生物科技", "算法", "人类未来"],
         description="面向未来讨论人工智能、生物技术和数据主义可能带来的社会变化，追问算法比人更了解自己之后，自由意志、人的价值与政治权力将如何变化，适合检索科技伦理和未来社会。"),
    dict(isbn="9787532772322", title="枪炮、病菌与钢铁：人类社会的命运", authors=[("贾雷德·戴蒙德", "美国")], translators=["谢延光"], category="历史", price=55.00,
         topics=["文明差异", "地理环境", "农业起源", "病菌", "技术传播"],
         description="从地理、动植物驯化、病菌和技术传播解释不同大陆社会发展的差异，反对以种族优劣说明历史。跨学科视角把生态环境与粮食生产、人口规模和国家形成联系起来。"),
    dict(isbn="9787108009821", title="万历十五年", authors=[("黄仁宇", "美国")], translators=[], category="历史", price=18.00,
         topics=["明代政治", "制度史", "张居正", "海瑞", "大历史观"],
         description="选取明代万历十五年前后的历史人物与事件，分析皇帝、文官集团、财政和军事制度之间的牵制。通过张居正、海瑞等人的处境，说明个人努力如何受到制度结构限制。"),
    dict(isbn="9787208161603", title="乡土中国", authors=[("费孝通", "中国")], translators=[], category="社会学", price=None,
         topics=["差序格局", "熟人社会", "礼治秩序", "乡村社会", "社会结构"],
         description="以简洁篇幅分析中国乡村社会的结构，提出差序格局、礼治秩序、无讼和长老统治等概念，帮助理解熟人关系、家族制度、道德规范及现代化过程中的社会变化。"),
    dict(isbn="9787506394864", title="苏菲的世界", authors=[("乔斯坦·贾德", "挪威")], translators=["萧宝森"], category="哲学", price=38.00,
         topics=["哲学入门", "西方哲学史", "存在", "知识", "成长小说"],
         description="少女苏菲通过神秘来信和哲学课程接触从古希腊到现代的重要思想家。小说把‘我是谁’‘世界从何而来’等问题融入悬念故事，适合作为西方哲学史与批判性思考的入门读物。"),
    dict(isbn="9787532761760", title="局外人", authors=[("阿尔贝·加缪", "法国")], translators=["柳鸣九"], category="外国文学", price=32.00,
         topics=["荒诞哲学", "存在主义", "社会规范", "审判", "异化"],
         description="默尔索在母亲葬礼后的平静表现，与后来案件审判中社会对他的道德评判形成冲突。小说以冷峻叙述呈现个体与规范的疏离，引导读者思考荒诞、真实和存在的意义。"),
    dict(isbn="9787532749003", title="月亮和六便士", authors=[("威廉·萨默塞特·毛姆", "英国")], translators=["傅惟慈"], category="外国文学", price=32.00,
         topics=["艺术理想", "自由", "世俗生活", "高更", "自我实现"],
         description="以画家高更的经历为灵感，讲述斯特里克兰放弃稳定生活、追求绘画理想的过程。作品不把主人公简单塑造成英雄，而是让艺术激情、个人自由与对他人的伤害同时接受审视。"),
    dict(isbn="9787544258609", title="白夜行", authors=[("东野圭吾", "日本")], translators=["刘姿君"], category="推理小说", price=39.50,
         topics=["悬疑推理", "人性", "童年创伤", "共生关系", "犯罪"],
         description="围绕一桩多年未解的案件，追踪唐泽雪穗与桐原亮司看似分离又彼此牵连的人生。叙事通过周围人物逐渐拼出真相，重点呈现秘密、伤害和共生关系造成的长期阴影。"),
    dict(isbn="9787544267618", title="嫌疑人X的献身", authors=[("东野圭吾", "日本")], translators=["赵峻"], category="推理小说", price=35.00,
         topics=["数学天才", "逻辑推理", "牺牲", "犯罪谜局", "汤川学"],
         description="数学天才石神为帮助邻居掩盖案件设计严密谜局，物理学家汤川学则从逻辑与人情两端逼近真相。小说将诡计、推理和人物牺牲结合，讨论理性能否安排爱与道德。"),
    dict(isbn="9787302423287", title="机器学习", authors=[("周志华", "中国")], translators=[], category="人工智能", price=88.00,
         topics=["机器学习", "模型评估", "决策树", "支持向量机", "集成学习", "聚类"],
         description="系统介绍机器学习基础与主要方法，包括模型评估、线性模型、决策树、神经网络、支持向量机、贝叶斯分类、集成学习和聚类，适合作为人工智能课程与算法实践的教材。"),
    dict(isbn="9787115461476", title="深度学习", authors=[("伊恩·古德费洛", "美国"), ("约书亚·本吉奥", "加拿大"), ("亚伦·库维尔", "美国")], translators=["赵申剑", "黎彧君", "符天凡", "李凯"], category="人工智能", price=168.00,
         topics=["深度学习", "神经网络", "卷积网络", "循环网络", "表示学习", "优化"],
         description="深度学习领域经典教材，从线性代数、概率和数值优化出发，讲解前馈网络、正则化、卷积网络、循环网络及表示学习，适合理解现代人工智能模型的理论基础。"),
    dict(isbn="9787302517276", title="统计学习方法（第2版）", authors=[("李航", "中国")], translators=[], category="人工智能", price=98.00,
         topics=["统计学习", "监督学习", "感知机", "隐马尔可夫模型", "条件随机场"],
         description="从统计学习角度讲解监督学习的主要模型，包括感知机、朴素贝叶斯、决策树、逻辑斯蒂回归、支持向量机、隐马尔可夫模型和条件随机场，兼顾公式推导与算法步骤。"),
    dict(isbn="9787115428028", title="Python编程：从入门到实践", authors=[("埃里克·马瑟斯", "美国")], translators=["袁国忠"], category="计算机科学", price=89.00,
         topics=["Python", "编程入门", "项目实践", "数据可视化", "Web开发"],
         description="面向初学者介绍 Python 语法、数据结构、函数、类、文件与测试，并通过游戏、数据可视化和 Web 应用项目组织练习，适合作为本实验后端与数据处理编程的参考书。"),
    dict(isbn="9787111407010", title="算法导论（原书第3版）", authors=[("托马斯·H. 科尔曼", "美国"), ("查尔斯·E. 雷瑟森", "美国"), ("罗纳德·L. 里维斯特", "美国"), ("克利福德·斯坦", "美国")], translators=["殷建平", "徐云", "王刚", "刘晓光", "苏明", "邹恒明", "王宏志"], category="计算机科学", price=128.00,
         topics=["算法", "数据结构", "动态规划", "图算法", "复杂度分析"],
         description="全面介绍算法设计与分析，覆盖渐近复杂度、排序、数据结构、动态规划、贪心算法和图算法。既强调数学证明，也给出伪代码，适合作为计算机科学基础工具书。"),
]

PUBLISHERS = {
    "9787508672069": "中信出版社",
}

SAMPLE_INVENTORY = [
    (4, 3, "ON_SHELF"), (3, 2, "ON_SHELF"), (3, 0, "ON_SHELF"), (5, 4, "ON_SHELF"),
    (6, 5, "ON_SHELF"), (4, 3, "ON_SHELF"), (3, 2, "ON_SHELF"), (2, 1, "OFF_SHELF"),
    (4, 3, "ON_SHELF"), (5, 4, "ON_SHELF"), (4, 3, "ON_SHELF"), (3, 2, "ON_SHELF"),
    (3, 2, "ON_SHELF"), (5, 5, "ON_SHELF"), (4, 3, "ON_SHELF"), (3, 2, "ON_SHELF"),
    (4, 4, "ON_SHELF"), (4, 2, "ON_SHELF"), (3, 1, "ON_SHELF"), (5, 3, "ON_SHELF"),
    (5, 2, "ON_SHELF"), (4, 4, "ON_SHELF"), (6, 5, "ON_SHELF"), (2, 1, "ON_SHELF"),
]


def source_year(raw: dict) -> int:
    text = raw["fields"].get("出版时间", "")
    match = re.search(r"(?:19|20)\d{2}", text)
    if not match:
        raise ValueError(f"缺少出版年份：{raw['input_isbn']}")
    return int(match.group())


def download_cover(session: requests.Session, url: str, referer: str, destination: Path) -> dict:
    response = session.get(url, headers={"Referer": referer}, timeout=(8, 30))
    response.raise_for_status()
    if not response.headers.get("Content-Type", "").startswith("image/"):
        raise ValueError(f"封面响应不是图片：{url}")
    with Image.open(io.BytesIO(response.content)) as image:
        image.load()
        width, height = image.size
        if width < 100 or height < 100:
            raise ValueError(f"封面尺寸异常：{width}x{height}")
        if image.format != "JPEG":
            image.convert("RGB").save(destination, "JPEG", quality=92)
        else:
            destination.write_bytes(response.content)
    payload = destination.read_bytes()
    return {"width": width, "height": height, "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}


def main() -> None:
    COVERS.mkdir(parents=True, exist_ok=True)
    raw_path = OUT / "collected_raw.json"
    raw_records = json.loads(raw_path.read_text(encoding="utf-8"))
    raw_by_isbn = {r["input_isbn"]: r for r in raw_records}
    if len(BOOKS) != 24 or len({b["isbn"] for b in BOOKS}) != 24:
        raise ValueError("必须为 24 本且 ISBN 不重复")

    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (compatible; SeekDB-course-project/1.0; educational cover caching)"
    output = []
    for index, (book, inventory) in enumerate(zip(BOOKS, SAMPLE_INVENTORY), 1):
        isbn = book["isbn"]
        raw = raw_by_isbn[isbn]
        joined_fields = " ".join(raw.get("fields", {}).values())
        match = re.search(r"ISBN:\s*(\d{13})", joined_fields)
        raw["page_isbn"] = match.group(1) if match else ""
        raw["isbn_match"] = raw["page_isbn"] == isbn
        raw["cover_url"] = raw["cover_url"].replace("/s/public/", "/l/public/")
        if not raw["isbn_match"]:
            raise ValueError(f"来源页 ISBN 不匹配：{isbn} / {raw['page_isbn']}")
        book_id = f"B{index:03d}"
        cover_path = COVERS / f"{book_id}.jpg"
        if cover_path.exists():
            with Image.open(cover_path) as im:
                width, height = im.size
            payload = cover_path.read_bytes()
            cover_check = {"width": width, "height": height, "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
        else:
            cover_check = download_cover(session, raw["cover_url"], raw["source_page"], cover_path)
            time.sleep(0.5)
        total, available, status = inventory
        authors = [{"name": name, "country": country, "author_order": n} for n, (name, country) in enumerate(book["authors"], 1)]
        record = {
            "book_id": book_id,
            "isbn": isbn,
            "title": book["title"],
            "authors": authors,
            "author_names": [a["name"] for a in authors],
            "translators": book["translators"],
            "publisher": PUBLISHERS.get(isbn, raw["fields"]["出版社"]),
            "publish_year": source_year(raw),
            "category": book["category"],
            "price_cny": book["price"],
            "description": book["description"],
            "topics": book["topics"],
            "sample_inventory": {"total_copies": total, "available_copies": available, "status": status},
            "cover": {
                "local_path": f"covers/{book_id}.jpg",
                "source_url": raw["cover_url"],
                "source_page": raw["source_page"],
                "source": "豆瓣读书",
                **cover_check,
            },
            "data_notes": "出版信息与封面来自来源页；简介和主题词为实验改写；馆藏数量与状态为虚构测试数据。",
        }
        record["source_text"] = "；".join([
            f"书名：{record['title']}",
            f"作者：{'、'.join(record['author_names'])}",
            f"类别：{record['category']}",
            f"主题词：{'、'.join(record['topics'])}",
            f"简介：{record['description']}",
        ])
        output.append(record)
        print(f"[{index}/24] {book_id} {record['title']} {cover_check['width']}x{cover_check['height']}", flush=True)

    raw_path.write_text(json.dumps([raw_by_isbn[b["isbn"]] for b in BOOKS], ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "books.json").write_text(json.dumps({
        "dataset": "SeekDB 智能图书馆实验书籍素材库",
        "version": "1.0",
        "collected_at": date.today().isoformat(),
        "book_count": len(output),
        "books": output,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    with (OUT / "books.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = ["book_id", "isbn", "title", "authors", "translators", "publisher", "publish_year", "category", "price_cny", "description", "topics", "total_copies", "available_copies", "status", "cover_path", "cover_source_page", "source_text"]
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for b in output:
            writer.writerow({
                "book_id": b["book_id"], "isbn": b["isbn"], "title": b["title"],
                "authors": "、".join(b["author_names"]), "translators": "、".join(b["translators"]),
                "publisher": b["publisher"], "publish_year": b["publish_year"], "category": b["category"],
                "price_cny": b["price_cny"] if b["price_cny"] is not None else "",
                "description": b["description"], "topics": "、".join(b["topics"]),
                **b["sample_inventory"], "cover_path": b["cover"]["local_path"],
                "cover_source_page": b["cover"]["source_page"], "source_text": b["source_text"],
            })

    categories = sorted({b["category"] for b in output})
    lines = [
        "# 书籍封面及书籍信息素材库", "",
        f"共 **{len(output)} 本**，{len(categories)} 个类别，封面均保存在 `covers/`，以 `book_id` 命名。", "",
        "- `books.json`：完整结构化数据，含作者、译者、主题词、简介、示例馆藏、封面来源及 SHA-256。",
        "- `books.csv`：Excel 兼容的平面表，ISBN 建议按文本列读取。",
        "- `covers/`：本地 JPEG 封面。",
        "- `collected_raw.json`：公开来源页的原始采集字段。",
        "- `validation_report.json`：数量、ISBN、图片及文件完整性检查结果。", "",
        "## 使用边界", "",
        "出版信息和封面用于课程实验演示；封面著作权归出版社、作者或设计者等权利人所有，不建议用于商业发布。简介与主题词是为语义检索实验改写的内容。馆藏数量、可借数量和上下架状态均为虚构测试数据。价格为对应版本的公开定价；缺失值保留为空，不作猜测。", "",
        "## 书目与封面", "",
    ]
    for b in output:
        price = f"￥{b['price_cny']:.2f}" if b["price_cny"] is not None else "未收录"
        lines.extend([
            f"### {b['book_id']}｜{b['title']}", "",
            f"<img src=\"covers/{b['book_id']}.jpg\" alt=\"{b['title']}封面\" width=\"140\">", "",
            f"- **作者**：{'、'.join(b['author_names'])}" + (f"；**译者**：{'、'.join(b['translators'])}" if b["translators"] else ""),
            f"- **ISBN**：{b['isbn']}",
            f"- **出版**：{b['publisher']}，{b['publish_year']} 年；**类别**：{b['category']}；**定价**：{price}",
            f"- **主题词**：{'、'.join(b['topics'])}",
            f"- **简介**：{b['description']}",
            f"- **示例馆藏**：{b['sample_inventory']['available_copies']}/{b['sample_inventory']['total_copies']} 册可借；状态 `{b['sample_inventory']['status']}`",
            f"- **来源**：[{b['cover']['source']}]({b['cover']['source_page']})；[封面原图]({b['cover']['source_url']})", "",
        ])
    (OUT / "catalog.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
