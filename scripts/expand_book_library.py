"""把 24 本基础素材扩展为 80 本、8 个类别，并重新生成全部交付文件。"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import time
from datetime import date
from pathlib import Path

import requests
from PIL import Image

from build_book_library import download_cover, source_year

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "book_library"
COVERS = OUT / "covers"
CATEGORIES = ["科幻小说", "中国文学", "外国文学", "历史", "社会学", "哲学", "人工智能", "计算机科学"]

# 新增书的简介和主题词均为课程语义检索改写；作者、译者按对应版本整理。
NEW_BOOKS = [
    dict(isbn="9787539983295", title="银河帝国1：基地", authors=[("艾萨克·阿西莫夫", "美国")], translators=["叶李华"], topics=["心理史学", "银河帝国", "文明衰亡", "科学预测", "太空歌剧"], description="银河帝国走向衰亡之际，哈里·谢顿用心理史学预测未来，并在银河边缘建立基地以保存知识。小说将数学预测、政治危机与文明复兴结合，适合检索宏大历史尺度的科幻作品。"),
    dict(isbn="9787539967363", title="沙丘", authors=[("弗兰克·赫伯特", "美国")], translators=["潘振华"], topics=["沙漠星球", "香料", "生态", "权力斗争", "预言"], description="保罗·厄崔迪家族前往沙漠星球厄拉科斯，围绕珍贵香料卷入政治与宗教冲突。作品把生态系统、资源争夺、殖民权力和预言叙事结合，构建复杂的未来社会。"),
    dict(isbn="9787544738767", title="仿生人会梦见电子羊吗？", authors=[("菲利普·迪克", "美国")], translators=["姚向辉"], topics=["仿生人", "人工智能", "身份认同", "共情", "反乌托邦"], description="赏金猎人德卡德在核战后的世界追捕逃亡仿生人，却不断遭遇真实与人工生命的边界问题。小说通过共情测试、电子动物和身份危机，追问何以为人以及机器是否拥有内在生活。"),
    dict(isbn="9787539951331", title="神经漫游者", authors=[("威廉·吉布森", "美国")], translators=["Denovo"], topics=["赛博朋克", "网络空间", "黑客", "人工智能", "虚拟现实"], description="黑客凯斯受雇进入网络空间执行任务，逐渐发现幕后人工智能的目标。作品以高科技与底层生活并置的赛博朋克世界，讨论资本垄断、人体改造、数据自由和机器意识。"),
    dict(isbn="9787533944940", title="安德的游戏", authors=[("奥森·斯科特·卡德", "美国")], translators=["李毅"], topics=["战争训练", "虫族", "天才少年", "模拟游戏", "道德责任"], description="面对虫族威胁，少年安德被送入战斗学校，通过模拟战争学习指挥与协作。故事在天才成长、军事训练和游戏规则之外，追问信息不透明时个人应为胜利承担怎样的道德责任。"),
    dict(isbn="9787544757225", title="火星救援", authors=[("安迪·威尔", "美国")], translators=["陈灼"], topics=["火星求生", "航天工程", "科学计算", "国际救援", "技术实践"], description="宇航员马克·沃特尼被独自留在火星，只能利用基地物资、植物学和工程计算维持生命。小说以任务日志呈现问题拆解与实验过程，同时描写地球团队协作展开救援。"),

    dict(isbn="9787506365680", title="许三观卖血记", authors=[("余华", "中国")], translators=[], topics=["底层生活", "家庭责任", "卖血", "苦难", "亲情"], description="许三观多次依靠卖血渡过家庭难关，身体损耗与父亲、丈夫的责任交织在一起。小说以朴素而带有幽默感的叙述，呈现普通人在贫困和时代变化中守护家庭的愿望。"),
    dict(isbn="9787020096879", title="白鹿原", authors=[("陈忠实", "中国")], translators=[], topics=["关中乡村", "家族历史", "土地", "宗法制度", "社会变革"], description="以关中白鹿原上白、鹿两家的关系为中心，展现乡村社会在数十年历史变动中的冲突与重组。土地、宗族、礼俗和革命共同影响人物命运，构成一部地方家族史诗。"),
    dict(isbn="9787530212837", title="穆斯林的葬礼", authors=[("霍达", "中国")], translators=[], topics=["家族命运", "玉器工艺", "信仰", "爱情", "民族文化"], description="围绕一个回族玉器世家两代人的经历，交织工艺传承、家庭秘密、爱情和信仰。作品通过不同人物的选择，呈现战争与和平年代中个人命运、民族文化和伦理关系的碰撞。"),
    dict(isbn="9787108063106", title="我们仨", authors=[("杨绛", "中国")], translators=[], topics=["家庭回忆", "亲情", "钱钟书", "离别", "学者生活"], description="杨绛以回忆和梦境书写与钱钟书、钱瑗共同生活的岁月，从日常相处写到亲人离去。文字节制温暖，重点呈现家庭之间的理解、学术生活和漫长告别中的思念。"),
    dict(isbn="9787530216590", title="沉默的大多数", authors=[("王小波", "中国")], translators=[], topics=["杂文", "独立思考", "知识分子", "个体尊严", "幽默"], description="收录王小波讨论知识、文化、伦理和个体尊严的杂文。作者以幽默和逻辑反思话语权力与从众心理，强调独立思考、有趣生活和尊重差异，适合检索理性精神与公共表达。"),
    dict(isbn="9787535447340", title="文化苦旅", authors=[("余秋雨", "中国")], translators=[], topics=["文化散文", "历史遗迹", "旅行", "文明记忆", "中华文化"], description="以旅行中的历史遗迹和文化空间为线索，书写敦煌、都江堰、古城与文人的历史记忆。散文将现场见闻、史料联想和文明反思结合，关注文化遗产所承载的兴衰与选择。"),
    dict(isbn="9787530214787", title="撒哈拉的故事", authors=[("三毛", "中国")], translators=[], topics=["旅行文学", "撒哈拉", "异域生活", "自由", "日常冒险"], description="记录三毛在撒哈拉沙漠生活的见闻，从简陋居所、邻里交往到荒漠旅行，呈现不同文化接触中的误解与温情。作品语言明快，突出自由、好奇和普通日常中的冒险。"),
    dict(isbn="9787530211168", title="倾城之恋", authors=[("张爱玲", "中国")], translators=[], topics=["爱情小说", "都市男女", "战争", "家庭关系", "世态人情"], description="收录张爱玲描写都市男女情感与家庭关系的小说。同名作品在战争背景下展开白流苏与范柳原的试探和选择，以精细冷静的语言呈现爱情、现实利益与社会风气。"),

    dict(isbn="9787532747993", title="一九八四", authors=[("乔治·奥威尔", "英国")], translators=["董乐山"], topics=["反乌托邦", "极权主义", "思想控制", "监控", "语言操纵"], description="温斯顿生活在被老大哥全面监控的社会，历史不断被改写，语言也被用于限制思想。小说通过个人反抗与情感经历，揭示极权统治如何控制事实、记忆和人的内心。"),
    dict(isbn="9787532751457", title="动物农场", authors=[("乔治·奥威尔", "英国")], translators=["荣如德"], topics=["政治寓言", "反乌托邦", "革命", "权力异化", "平等"], description="农场动物推翻人类主人并建立平等社会，猪却逐步掌握特权、修改规则。寓言以简明故事呈现革命理想的异化，讨论宣传、权力集中和‘所有动物一律平等’口号的变形。"),
    dict(isbn="9787020042494", title="小王子", authors=[("安托万·德·圣-埃克苏佩里", "法国")], translators=["马振骋"], topics=["童话", "友谊", "孤独", "爱", "成长"], description="飞行员在沙漠遇见来自小行星的小王子，听他讲述访问不同星球及与玫瑰、狐狸相处的经历。童话借儿童视角审视权力、虚荣和功利，强调关系中的责任与理解。"),
    dict(isbn="9787532740093", title="老人与海", authors=[("欧内斯特·海明威", "美国")], translators=["吴劳"], topics=["海洋", "老人", "尊严", "意志", "人与自然"], description="老渔夫圣地亚哥连续多日没有收获，独自远航后与大鱼和鲨鱼搏斗。小说以简洁语言表现体力衰竭中的坚持，讨论失败、尊严以及人与自然之间既对抗又依存的关系。"),
    dict(isbn="9787208061644", title="追风筝的人", authors=[("卡勒德·胡赛尼", "美国")], translators=["李继宏"], topics=["阿富汗", "友谊", "救赎", "战争", "成长"], description="阿米尔与哈桑的友谊因背叛留下长久阴影，成年后的阿米尔在战乱背景下重返故乡寻找弥补机会。小说把个人愧疚、父子关系与阿富汗社会变迁连接起来，主题是勇气与救赎。"),
    dict(isbn="9787544270878", title="解忧杂货店", authors=[("东野圭吾", "日本")], translators=["李盈春"], topics=["温情小说", "时间连接", "人生选择", "善意", "信件"], description="一家废弃杂货店在不同时空之间接收和回复求助信件，几位偶然闯入者由此改变陌生人的命运。故事通过多线人物和回环结构，讨论梦想、家庭、挫折与微小善意的影响。"),
    dict(isbn="9787532742929", title="挪威的森林", authors=[("村上春树", "日本")], translators=["林少华"], topics=["青春", "孤独", "爱情", "死亡", "成长"], description="渡边在大学时代面对友人离世，与直子、绿子建立不同形式的情感联系。小说以平静回忆书写青年的孤独、精神困境和亲密需求，呈现成长中无法轻易解决的失去。"),
    dict(isbn="9787544722766", title="杀死一只知更鸟", authors=[("哈珀·李", "美国")], translators=["高红梅"], topics=["种族歧视", "法律正义", "儿童成长", "同理心", "美国南方"], description="通过斯库特等孩子的视角，讲述律师阿蒂克斯为被诬告的黑人辩护的故事。小镇偏见与父亲的道德坚持形成对照，讨论正义、同理心以及儿童如何认识复杂社会。"),
    dict(isbn="9787544258975", title="霍乱时期的爱情", authors=[("加西亚·马尔克斯", "哥伦比亚")], translators=["杨玲"], topics=["爱情", "时间", "衰老", "婚姻", "拉丁美洲"], description="弗洛伦蒂诺与费尔明娜年轻时的感情被现实阻断，多年后两人再次相遇。小说跨越漫长岁月，比较激情、婚姻、习惯与衰老，呈现爱情并非单一理想形态。"),

    dict(isbn="9787301074237", title="全球通史（第7版 上册）", authors=[("L. S. 斯塔夫里阿诺斯", "美国")], translators=["吴象婴等"], topics=["世界史", "文明演进", "全球史观", "史前社会", "技术变革"], description="以全球史视角梳理从史前人类到近代世界的文明演进，比较不同地区的农业、帝国、宗教和技术交流。上册适合检索人类文明起源、跨区域联系与社会结构变化。"),
    dict(isbn="9787101003048", title="史记（全十册）", authors=[("司马迁", "中国")], translators=[], topics=["纪传体史书", "中国古代史", "人物传记", "制度", "史学经典"], description="以本纪、表、书、世家和列传记录上古至汉代的历史，既叙述政治兴衰，也保存众多人物言行与社会制度材料。作为纪传体史书经典，可用于历史、人物和文献检索演示。"),
    dict(isbn="9787108040367", title="中国历代政治得失", authors=[("钱穆", "中国")], translators=[], topics=["中国政治制度", "汉唐宋明清", "中央与地方", "选官制度", "赋税"], description="通过汉、唐、宋、明、清等朝代比较政府组织、选举、赋税和国防制度，分析制度形成的历史条件及利弊。重点不是简单评判帝王，而是理解政治结构如何随时代调整。"),
    dict(isbn="9787108037909", title="叫魂：1768年中国妖术大恐慌", authors=[("孔飞力", "美国")], translators=["陈兼", "刘昶"], topics=["清代历史", "社会恐慌", "官僚制度", "谣言", "权力运作"], description="从1768年围绕妖术的社会恐慌入手，追踪地方官员、皇帝与民间社会如何回应传闻。研究通过具体事件分析清代官僚体系、信息传递和群众心理，而非停留在奇闻叙述。"),
    dict(isbn="9787308161459", title="丝绸之路：一部全新的世界史", authors=[("彼得·弗兰科潘", "英国")], translators=["邵旭东", "孙芳"], topics=["丝绸之路", "东西方交流", "贸易", "宗教传播", "全球史"], description="把欧亚大陆中部和东西方交通网络置于世界史中心，讲述商品、宗教、疾病和权力如何沿路线传播。作品重新连接欧洲、亚洲与中东历史，适合检索文明交流和全球贸易。"),
    dict(isbn="9787513923927", title="棉花帝国：一部资本主义全球史", authors=[("斯文·贝克特", "美国")], translators=["徐轶杰", "杨燕"], topics=["棉花", "资本主义", "全球贸易", "工业革命", "劳动制度"], description="以棉花产业为线索，连接种植园劳动、殖民扩张、纺织工业和全球金融，说明现代资本主义如何在跨洲网络中形成。作品关注商品背后的劳动、国家权力与不平等。"),

    dict(isbn="9787301174814", title="江村经济", authors=[("费孝通", "中国")], translators=[], topics=["田野调查", "乡村经济", "蚕丝业", "家庭结构", "社会变迁"], description="基于对江苏开弦弓村的田野调查，分析土地、家庭、手工业和市场如何共同维持乡村生活。作品以具体材料呈现现代工业进入农村后产生的经济与社会变化。"),
    dict(isbn="9787301247099", title="与社会学同游：人文主义的视角", authors=[("彼得·L. 伯格", "美国")], translators=["何道宽"], topics=["社会学入门", "人与社会", "角色", "社会建构", "人文主义"], description="以‘人在社会’‘社会在人’和‘社会如戏’等视角介绍社会学，讨论角色、制度与个人自由。写法不追求教科书式面面俱到，而是训练读者从日常经验中发现社会结构。"),
    dict(isbn="9787100087841", title="菊与刀：日本文化诸模式（增订版）", authors=[("鲁思·本尼迪克特", "美国")], translators=["吕万和", "熊达云", "王智新"], topics=["文化人类学", "日本文化", "耻感文化", "等级制度", "行为模式"], description="从文化人类学角度分析日本社会中的等级、恩情、义务与道德观念，以‘菊’和‘刀’概括看似矛盾的文化特征。阅读时也应注意其战争背景与跨文化概括的局限。"),
    dict(isbn="9787801093660", title="乌合之众：大众心理研究", authors=[("古斯塔夫·勒庞", "法国")], translators=["冯克利"], topics=["群体心理", "群众行为", "暗示", "领袖", "社会心理"], description="研究个人进入群体后在情绪、判断和行动上的变化，讨论暗示、传染、领袖和群体信念。作为早期社会心理著作具有历史影响，但其部分概括需要结合现代研究批判理解。"),
    dict(isbn="9787508648286", title="娱乐至死", authors=[("尼尔·波兹曼", "美国")], translators=["章艳"], topics=["媒介批判", "电视", "公共讨论", "信息娱乐化", "传播学"], description="分析电视媒介如何把新闻、政治、教育和宗教转化为娱乐内容，进而改变公共讨论的理性结构。核心不只是批评娱乐节目，而是说明媒介形式本身会塑造人们理解世界的方式。"),
    dict(isbn="9787508648279", title="童年的消逝", authors=[("尼尔·波兹曼", "美国")], translators=["吴燕莛"], topics=["童年", "媒介", "印刷文化", "电视文化", "教育"], description="从印刷术、识字教育与电视传播的变化讨论‘童年’概念的形成和弱化。作品关注儿童与成人之间信息边界的变化，适合检索媒介环境、教育和社会角色相关主题。"),
    dict(isbn="9787552036107", title="工作、消费主义和新穷人", authors=[("齐格蒙特·鲍曼", "英国")], translators=["郭楠"], topics=["消费社会", "工作伦理", "贫困", "社会排斥", "现代化"], description="分析社会从生产者组织方式转向消费者组织方式后，工作伦理、身份与贫困含义的变化。鲍曼关注无法有效参与消费的人如何被边缘化，并讨论福利制度与社会排斥。"),

    dict(isbn="9787100017565", title="理想国", authors=[("柏拉图", "古希腊")], translators=["郭斌和", "张竹明"], topics=["正义", "城邦", "哲学王", "教育", "洞穴寓言"], description="以苏格拉底对话讨论正义、灵魂、教育与理想城邦，包含洞穴寓言和哲学王等著名思想。作品同时涉及伦理、政治和知识论，适合检索什么是正义及理想社会如何可能。"),
    dict(isbn="9787301215692", title="中国哲学简史", authors=[("冯友兰", "中国")], translators=["涂又光"], topics=["中国哲学史", "儒家", "道家", "墨家", "宋明理学"], description="简明梳理中国哲学主要传统，从先秦诸子到宋明理学及近代转变，介绍儒家、道家、墨家等思想的问题意识。适合作为中国哲学入门与概念检索材料。"),
    dict(isbn="9787100004824", title="西方哲学史（上卷）", authors=[("伯特兰·罗素", "英国")], translators=["何兆武", "李约瑟"], topics=["西方哲学史", "古希腊哲学", "中世纪哲学", "社会背景", "罗素"], description="罗素把哲学家置于政治、宗教和社会背景中加以评述，上卷主要覆盖古代与中世纪思想。作品兼顾哲学论证与历史联系，语言鲜明，也体现作者自身的分析哲学立场。"),
    dict(isbn="9787513306331", title="哲学的故事", authors=[("威尔·杜兰特", "美国")], translators=["蒋剑峰", "张程程"], topics=["哲学入门", "哲学家传记", "思想史", "人生问题", "经典导读"], description="通过柏拉图、亚里士多德、斯宾诺莎、康德、尼采等哲学家的生平与时代介绍主要思想。写法重视故事性和可读性，适合初步了解不同哲学体系如何回应知识、伦理与人生问题。"),
    dict(isbn="9787208121003", title="人生的智慧", authors=[("阿图尔·叔本华", "德国")], translators=["韦启昌"], topics=["幸福", "人生哲学", "孤独", "欲望", "叔本华"], description="围绕健康、品格、财富、名誉和闲暇讨论如何尽可能减少痛苦、获得内在满足。叔本华强调精神生活与独立判断，文字直白，但读者需结合其悲观主义哲学理解相关建议。"),
    dict(isbn="9787111495482", title="被讨厌的勇气", authors=[("岸见一郎", "日本"), ("古贺史健", "日本")], translators=["渠海霞"], topics=["阿德勒心理学", "课题分离", "自卑", "人际关系", "自由"], description="以青年与哲人的对话介绍阿德勒心理学，讨论自卑、人生目标、人际关系和课题分离。重点是个体不必依赖他人认可来决定价值，可为主动改变与承担责任提供思考框架。"),
    dict(isbn="9787508093499", title="活出生命的意义（新版）", authors=[("维克多·弗兰克尔", "奥地利")], translators=["吕娜"], topics=["意义疗法", "集中营经历", "生命意义", "苦难", "心理学"], description="弗兰克尔结合集中营经历和意义疗法，讨论人在极端苦难中如何保持内在自由并寻找责任与目标。后半部分介绍意义治疗的基本观点，适合检索生命意义与心理韧性。"),

    dict(isbn="9787302331094", title="人工智能：一种现代的方法（第3版）", authors=[("斯图尔特·罗素", "美国"), ("彼得·诺维格", "美国")], translators=["殷建平", "祝恩", "刘越", "陈跃新"], topics=["智能体", "搜索", "知识表示", "概率推理", "机器学习"], description="以智能体为统一框架，系统覆盖问题搜索、逻辑与知识表示、不确定性推理、机器学习、感知和行动。教材兼顾算法与理论基础，适合建立人工智能领域整体知识结构。"),
    dict(isbn="9787115681409", title="模式识别与机器学习", authors=[("克里斯托弗·M. 毕晓普", "英国")], translators=["陈翔等"], topics=["模式识别", "贝叶斯方法", "概率图模型", "核方法", "混合模型"], description="从概率论和决策论出发，讲解线性回归与分类、神经网络、核方法、图模型、混合模型和近似推断。教材强调贝叶斯视角，适合希望深入理解机器学习数学原理的读者。"),
    dict(isbn="9787115490841", title="动手学深度学习", authors=[("阿斯顿·张", "美国"), ("扎卡里·C. 立顿", "美国"), ("李沐", "中国"), ("亚历山大·J. 斯莫拉", "美国")], translators=[], topics=["深度学习实践", "PyTorch", "卷积网络", "循环网络", "优化算法"], description="把数学说明、算法图示和可运行代码结合起来，涵盖深度学习基础、卷积与循环网络、优化和计算性能。适合边读边做实验，理解模型从公式到训练实现的过程。"),
    dict(isbn="9787115485588", title="深度学习入门：基于Python的理论与实现", authors=[("斋藤康毅", "日本")], translators=["陆宇杰"], topics=["Python", "神经网络", "反向传播", "卷积网络", "从零实现"], description="不依赖高级框架，从感知机、激活函数和损失函数开始，用 Python 与 NumPy 实现神经网络、反向传播和卷积网络。适合通过小规模代码理解深度学习基本机制。"),
    dict(isbn="9787115317957", title="机器学习实战", authors=[("彼得·哈灵顿", "美国")], translators=["李锐", "李鹏", "曲亚东", "王斌"], topics=["机器学习代码", "分类", "回归", "聚类", "Python"], description="以 Python 示例讲解分类、回归、聚类和关联分析等常见机器学习任务，包括 k 近邻、决策树、逻辑回归、支持向量机和 AdaBoost，侧重算法的实际使用与代码流程。"),

    dict(isbn="9787121022982", title="代码大全（第2版）", authors=[("史蒂夫·迈克康奈尔", "美国")], translators=["金戈等"], topics=["软件构建", "代码质量", "设计", "测试", "重构"], description="围绕软件构建全过程讨论变量、函数、类、控制结构、设计、调试和测试，提供大量可操作的编码实践。适合用于改进实验项目的可读性、错误处理与维护性。"),
    dict(isbn="9787115369093", title="重构：改善既有代码的设计", authors=[("马丁·福勒", "美国")], translators=["熊节"], topics=["重构", "代码坏味道", "自动化测试", "可维护性", "面向对象"], description="说明如何在不改变外部行为的前提下逐步改善代码结构，列出常见代码坏味道及对应重构手法。强调小步修改和自动化测试，可用于图书馆项目的持续整理。"),
    dict(isbn="9787111075752", title="设计模式：可复用面向对象软件的基础", authors=[("埃里克·伽玛", "美国"), ("理查德·赫尔姆", "美国"), ("拉尔夫·约翰逊", "美国"), ("约翰·威利斯迪斯", "美国")], translators=["李英军", "马晓星", "蔡敏", "刘建中"], topics=["设计模式", "面向对象", "创建型模式", "结构型模式", "行为型模式"], description="整理二十三种经典面向对象设计模式，分为创建型、结构型和行为型，讨论每种模式的问题、结构与适用场景。适合学习复用设计经验，也需避免脱离需求过度使用。"),
    dict(isbn="9787111135104", title="计算机程序的构造和解释（原书第2版）", authors=[("哈罗德·阿贝尔森", "美国"), ("杰拉尔德·杰伊·萨斯曼", "美国"), ("朱莉·萨斯曼", "美国")], translators=["裘宗燕"], topics=["程序设计", "抽象", "递归", "高阶函数", "解释器"], description="以 Scheme 为工具讨论过程抽象、数据抽象、递归、高阶函数、状态与求值器。重点不是某种语言的语法，而是理解程序如何构造复杂系统以及计算过程如何被解释。"),
    dict(isbn="9787111321330", title="深入理解计算机系统（原书第2版）", authors=[("兰德尔·E. 布莱恩特", "美国"), ("大卫·R. 奥哈拉伦", "美国")], translators=["龚奕利", "雷迎春"], topics=["计算机系统", "汇编", "存储器层次", "链接", "异常控制流"], description="从程序员视角介绍数据表示、机器级程序、处理器、存储器层次、链接、异常、虚拟内存和系统级输入输出，帮助理解高级语言代码在真实计算机上的执行过程。"),
    dict(isbn="9787115508232", title="操作系统导论", authors=[("雷姆兹·H. 阿尔帕西-杜索", "美国"), ("安德烈亚·C. 阿尔帕西-杜索", "美国")], translators=["王海鹏"], topics=["操作系统", "虚拟化", "并发", "持久化", "文件系统"], description="围绕虚拟化、并发和持久化介绍操作系统，覆盖进程、调度、地址空间、线程、锁与文件系统。结构清晰，适合理解数据库运行所依赖的底层系统机制。"),
    dict(isbn="9787111453789", title="计算机网络（第6版）", authors=[("詹姆斯·F. 库罗斯", "美国"), ("基思·W. 罗斯", "美国")], translators=["陈鸣"], topics=["计算机网络", "自顶向下", "TCP/IP", "HTTP", "传输层"], description="采用自顶向下方式，从应用层和 Web、HTTP 开始，依次介绍传输、网络、链路与无线网络安全等内容。适合理解本实验 Web 应用和客户端服务器通信基础。"),
    dict(isbn="9787111375296", title="数据库系统概念（原书第6版）", authors=[("亚伯拉罕·西尔伯沙茨", "美国"), ("亨利·F. 科思", "美国"), ("S. 苏达尔尚", "印度")], translators=["杨冬青等"], topics=["关系数据库", "SQL", "事务", "索引", "并发控制"], description="系统介绍关系模型、SQL、数据库设计、存储与索引、查询处理、事务和并发控制。内容与图书馆实验的表结构、约束、事务一致性和查询优化直接相关。"),
]


def price_from_raw(raw: dict) -> float | None:
    text = raw.get("fields", {}).get("出版时间", "")
    match = re.search(r"定价:\s*(\d+(?:\.\d+)?)", text)
    return float(match.group(1)) if match else None


def main() -> None:
    old_data = json.loads((OUT / "books.json").read_text(encoding="utf-8"))
    books = old_data["books"]
    if len(books) != 24:
        raise ValueError("扩展前必须为 24 本基础数据")
    for b in books:
        if b["category"] == "推理小说":
            b["category"] = "外国文学"
            b["source_text"] = b["source_text"].replace("类别：推理小说", "类别：外国文学")
    candidates = json.loads((OUT / "expansion_candidates.json").read_text(encoding="utf-8"))
    candidate_categories = {c["isbn"]: c["category"] for c in candidates}
    raw_records = json.loads((OUT / "collected_raw.json").read_text(encoding="utf-8"))
    raw_by_isbn = {r["input_isbn"]: r for r in raw_records}
    if len(NEW_BOOKS) != 56 or len({b["isbn"] for b in NEW_BOOKS}) != 56:
        raise ValueError("新增书必须为 56 本且 ISBN 不重复")
    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (compatible; SeekDB-course-project/1.0; educational cover caching)"
    for offset, book in enumerate(NEW_BOOKS, 25):
        isbn = book["isbn"]
        raw = raw_by_isbn[isbn]
        if not raw.get("isbn_match"):
            raise ValueError(f"来源页 ISBN 未匹配：{isbn}")
        book_id = f"B{offset:03d}"
        cover_path = COVERS / f"{book_id}.jpg"
        if cover_path.exists():
            with Image.open(cover_path) as im:
                width, height = im.size
            payload = cover_path.read_bytes()
            cover_check = {"width": width, "height": height, "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
        else:
            cover_check = download_cover(session, raw["cover_url"], raw["source_page"], cover_path)
            time.sleep(0.5)
        total = 2 + offset % 5
        available = offset % (total + 1)
        status = "OFF_SHELF" if offset % 17 == 0 else "ON_SHELF"
        authors = [{"name": name, "country": country, "author_order": n} for n, (name, country) in enumerate(book["authors"], 1)]
        record = {
            "book_id": book_id, "isbn": isbn, "title": book["title"], "authors": authors,
            "author_names": [a["name"] for a in authors], "translators": book["translators"],
            "publisher": raw["fields"]["出版社"], "publish_year": source_year(raw),
            "category": candidate_categories[isbn], "price_cny": price_from_raw(raw),
            "description": book["description"], "topics": book["topics"],
            "sample_inventory": {"total_copies": total, "available_copies": available, "status": status},
            "cover": {"local_path": f"covers/{book_id}.jpg", "source_url": raw["cover_url"], "source_page": raw["source_page"], "source": "豆瓣读书", **cover_check},
            "data_notes": "出版信息与封面来自来源页；简介和主题词为实验改写；馆藏数量与状态为虚构测试数据。",
        }
        record["source_text"] = "；".join([f"书名：{record['title']}", f"作者：{'、'.join(record['author_names'])}", f"类别：{record['category']}", f"主题词：{'、'.join(record['topics'])}", f"简介：{record['description']}"])
        books.append(record)
        print(f"[{offset}/80] {book_id} {record['title']} {cover_check['width']}x{cover_check['height']}", flush=True)

    selected_isbns = [b["isbn"] for b in books]
    (OUT / "collected_raw.json").write_text(json.dumps([raw_by_isbn[i] for i in selected_isbns], ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "books.json").write_text(json.dumps({"dataset": "SeekDB 智能图书馆实验书籍素材库", "version": "2.0", "collected_at": date.today().isoformat(), "book_count": 80, "category_count": 8, "categories": CATEGORIES, "books": books}, ensure_ascii=False, indent=2), encoding="utf-8")
    write_csv(books)
    write_catalog(books)
    print("已生成 80 本、8 类素材库", flush=True)


def write_csv(books: list[dict]) -> None:
    fields = ["book_id", "isbn", "title", "authors", "translators", "publisher", "publish_year", "category", "price_cny", "description", "topics", "total_copies", "available_copies", "status", "cover_path", "cover_source_page", "source_text"]
    with (OUT / "books.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for b in books:
            writer.writerow({"book_id": b["book_id"], "isbn": b["isbn"], "title": b["title"], "authors": "、".join(b["author_names"]), "translators": "、".join(b["translators"]), "publisher": b["publisher"], "publish_year": b["publish_year"], "category": b["category"], "price_cny": b["price_cny"] if b["price_cny"] is not None else "", "description": b["description"], "topics": "、".join(b["topics"]), **b["sample_inventory"], "cover_path": b["cover"]["local_path"], "cover_source_page": b["cover"]["source_page"], "source_text": b["source_text"]})


def write_catalog(books: list[dict]) -> None:
    lines = ["# 书籍封面及书籍信息素材库", "", "共 **80 本**，**8 个类别**，封面均保存在 `covers/`，以 `book_id` 命名。", "", "- `books.json`：完整结构化数据，含作者、译者、主题词、简介、示例馆藏、封面来源及 SHA-256。", "- `books.csv`：Excel 兼容的平面表，ISBN 建议按文本列读取。", "- `covers/`：80 张本地 JPEG 封面。", "- `collected_raw.json`：公开来源页的原始采集字段。", "- `validation_report.json`：数量、ISBN、图片及文件完整性检查结果。", "", "## 分类统计", ""]
    for category in CATEGORIES:
        lines.append(f"- {category}：{sum(b['category'] == category for b in books)} 本")
    lines.extend(["", "## 使用边界", "", "出版信息和封面用于课程实验演示；封面著作权归出版社、作者或设计者等权利人所有，不建议用于商业发布。简介与主题词是为语义检索实验改写的内容。馆藏数量、可借数量和上下架状态均为虚构测试数据。价格为对应版本的公开定价；缺失值保留为空，不作猜测。", "", "## 书目与封面", ""])
    for b in books:
        price = f"￥{b['price_cny']:.2f}" if b["price_cny"] is not None else "未收录"
        lines.extend([f"### {b['book_id']}｜{b['title']}", "", f"<img src=\"covers/{b['book_id']}.jpg\" alt=\"{b['title']}封面\" width=\"140\">", "", f"- **作者**：{'、'.join(b['author_names'])}" + (f"；**译者**：{'、'.join(b['translators'])}" if b["translators"] else ""), f"- **ISBN**：{b['isbn']}", f"- **出版**：{b['publisher']}，{b['publish_year']} 年；**类别**：{b['category']}；**定价**：{price}", f"- **主题词**：{'、'.join(b['topics'])}", f"- **简介**：{b['description']}", f"- **示例馆藏**：{b['sample_inventory']['available_copies']}/{b['sample_inventory']['total_copies']} 册可借；状态 `{b['sample_inventory']['status']}`", f"- **来源**：[{b['cover']['source']}]({b['cover']['source_page']})；[封面原图]({b['cover']['source_url']})", ""])
    (OUT / "catalog.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
