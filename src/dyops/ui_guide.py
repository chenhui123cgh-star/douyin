"""使用教程页：左侧选小节、右侧看内容，一屏只看一节，不再是一长条。"""
from __future__ import annotations

from typing import List, Sequence, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QListWidget, QScrollArea, QStackedWidget,
    QVBoxLayout, QWidget,
)

from .ui_common import card_head


class GuidePage(QWidget):
    """新手引导：左边是主题列表，右边只显示选中的那一节。"""

    SECTIONS = (
        "① 开始前",
        "② AI 推荐关键词",
        "③ 采集流程",
        "④ 私信发送",
        "⑤ 自动回复",
        "⑥ 消息聚合",
        "⑦ 自动养号",
        "⑧ 直播截流",
        "⑨ 实况大屏",
        "推荐参数",
        "常见问题",
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        title = QLabel("使用教程")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        subtitle = QLabel("左边选一节，右边看内容；带 ⚠ 的是必须注意的")
        subtitle.setObjectName("pageSubtitle")
        head.addWidget(subtitle)
        head.setAlignment(subtitle, Qt.AlignmentFlag.AlignBottom)
        head.addStretch(1)
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(14)

        self.nav = QListWidget()
        self.nav.setObjectName("guideNav")
        self.nav.setFixedWidth(152)
        self.nav.setFrameShape(QFrame.Shape.NoFrame)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for name in self.SECTIONS:
            self.nav.addItem(name)
        body.addWidget(self.nav, 0)

        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        root.addLayout(body, 1)

        self.stack.addWidget(self._page([
            self._steps_card("开始前（必做）", "login", [
                "1. 账号管理 →「登录账号」，扫码或粘贴 Cookie 登录抖音",
                "2. 登录后点「校验」确认会话有效；侧边栏账号管理的红角标归零就对了",
                "3. 多个账号时，右键每个账号单独配代理（同一个 IP 挂多个号容易被关联）",
                "⚠ 账号被标成「待人工处理」后，采集/私信都会跳过它，先处理再跑任务",
            ]),
        ]))

        self.stack.addWidget(self._page([
            self._steps_card("在系统设置里配 DeepSeek", "chart", [
                "1. 系统设置 → 往下滚到「AI 关键词推荐（DeepSeek）」",
                "2. API Key：填 sk-... 开头的密钥（留空表示不改已保存的 Key）",
                "3. 接口地址：默认 https://api.deepseek.com，用官方就照默认",
                "4. 模型：默认 deepseek-chat；想换就点「获取模型」拉列表再选",
                "5. 默认提示词：写清你的行业和客户，例：国际机票，客户是海外华人、留学生、商务出行",
            ]),
            self._steps_card("回到视频采集页用", "collect", [
                "1. 视频采集页 →「推荐关键词」→ 等几秒弹出推荐结果",
                "2. 逐条删改，确认后点「填入关键词」",
                "3. 再设采集上限 → 启动",
                "⚠ 不配 AI 也能用：手动每行填一个关键词，采集照常",
                "⚠ Key 用 Windows DPAPI 加密存在 data/ai_key.bin，不写进数据库明文",
            ]),
        ]))

        self.stack.addWidget(self._page([
            self._steps_card("视频 → 评论，两步走", "filter", [
                "1. 视频采集：填关键词 → 选账号 → 设采集上限 → 启动",
                "2. 采完在「视频结果」里勾选 → 右键「推送选中的到评论采集」",
                "3. 评论采集：设采集上限 → 启动",
                "⚠ 简介默认不采：要简介就在快速模式下勾「采集用户简介」，每个用户多一次资料请求",
                "⚠ 全量模式的资料链路只取手机号，简介列一定是空的（该勾选项被锁定）",
                "⚠ 没有评论的视频会自动跳过，不算失败",
                "⚠ 视频太大被「时长上限」截断时记成暂停，下次启动接着采，不会丢",
            ]),
            self._steps_card("「配置筛选」有讲究", "alert", [
                "1. 点「配置筛选」可按 时间/性别/日期/IP属地/有无手机号/包含词/排除词 缩小结果",
                "2. 填完点「应用」；筛选条件会记住，重开程序还在",
                "3. 手机号补采（全量模式）只补「筛选后」的评论用户，筛了国外就不会补国内",
                "⚠ 筛完表格是空的，说明这批数据里没有匹配项，不是程序坏了",
                "⚠ 手机号采集到的是公开信息；使用全量采集接口，一切行为后果由使用者自行承担一切法律责任",
            ]),
        ]))

        self.stack.addWidget(self._page([
            self._steps_card("私信发送", "send", [
                "1. 评论采集结果里勾选用户 → 右键「推送本次采集新增的到私信任务」",
                "2. 私信内容：新建模板，一行一条话术",
                "3. 私信任务：选模板 → 调发送间隔 → 立即启动",
                "⚠ 发送前会二次核对目标身份，对不上不发（防止发错人）",
                "⚠ 间隔太短会触发抖音限速，表现为「打开目标页超时」",
            ]),
            self._steps_card("目标状态怎么看", "list", [
                "待发送 → 还没轮到；已发送 → 成功",
                "发送失败 / 结果未知 → 可重置后重试（结果未知别急着重发，先人工核实）",
                "待人工处理 → 需要你去过验证；目标已注销 / 私密用户 → 发不了，删掉即可",
            ]),
        ]))

        self.stack.addWidget(self._page([
            self._steps_card("自动回复", "reply", [
                "1. 话术来自「私信内容」里的模板，先去那边建好",
                "2. 自动回复：勾选要监控的账号 → 设轮询间隔 → 启动",
                "3. 可以和采集/私信同时跑（用不同账号）",
                "⚠ 同一个客户回复超过设定次数后会跳过，避免刷屏",
            ]),
        ]))

        self.stack.addWidget(self._page([
            self._steps_card("看全部账号的进线私信", "reply", [
                "1. 左侧选账号 → 中间是会话列表 → 右侧是该账号的真实抖音私信页，可直接回复",
                "2. 点中间某条会话，右侧会自动打开它",
                "3. 登录态自动带过来，不用重新扫码（用的是账号管理里那个号的登录态）",
                "4. 每 20 秒读一次未读（「提醒设置」里可改间隔）",
                "5. 侧栏「消息聚合」红角标 = 所有账号未读合计，鼠标停上去能看说明",
            ]),
            self._steps_card("多账号一起盯", "list", [
                "「提醒设置」里可开后台监听，并设监听账号上限（默认 4 个）",
                "后台账号只更新未读和提醒，不占前台；切过去立刻就能看",
                "⚠ 每个后台账号约占一个网页的内存，账号多时别把上限调太高",
            ]),
            self._steps_card("新消息提醒", "alert", [
                "1.「提醒设置」里可开声音提醒",
                "2. 推送平台可选 不推送 / 飞书 / 钉钉；钉钉机器人开了加签就填密钥",
                "3. 填完点「测试推送」确认能收到",
                "⚠ 首次打开某账号只建立基线，不会把历史未读当成新消息推给你",
                "⚠ 之后只推「新出现的会话」或「未读数变大」，不会重复刷屏",
            ]),
        ]))

        self.stack.addWidget(self._page([
            self._steps_card("自动养号", "nurture", [
                "1. 必须先停掉采集 / 私信 / 自动回复（养号要独占浏览器）",
                "2. 勾选账号 → 设刷视频条数 → 启动",
                "3. 它会模拟浏览、点赞、看评论、看主页",
                "⚠ 点赞数是真实点上的数量；取不到视频身份时不计数，所以数字会偏保守",
            ]),
        ]))

        self.stack.addWidget(self._page([
            self._steps_card("采集直播间（关键词）", "collect", [
                "1. 直播截流 →「采集直播间」：一行一个关键词（旅行社/二手车/美甲…）",
                "2. 设「每关键词」条数（30–500）→ 启动；边采边出表，不用等整批",
                "3. 也可以「粘贴直播间链接」批量导入",
                "⚠ 搜索若提示「verify_check」，是出口 IP 被要求验证：换代理/换网络或隔一段时间再采",
            ]),
            self._steps_card("盯直播间（抓弹幕）", "filter", [
                "1. 勾选要盯的直播间 →「开始监控」（弹幕必须可见窗口才推，程序把窗口移到屏幕外）",
                "2.「同时监控」控制并发（1–15，8G 内存建议 2–3），超出的排队",
                "3.「每房间」到点自动换下一个；直播间下播也会立刻由队列补位",
                "4.「停止监控」后窗口会自己关，实测 2 秒内停干净",
            ]),
            self._steps_card("补资料（抖音号/UID/地区）", "chart", [
                "1. 弹幕里抖音号/UID 常常缺——点「补资料」或开「自动补资料」",
                "2. 补资料按 secUid 查用户主页，回填 昵称/抖音号/UID/地区(省)/性别/简介",
                "3.「自动补资料」= 监控结束后自动补，补完才推送私信（不补就是半成品）",
                "4. 查过的用户会记账，不会重复查；平台隐藏的会写「没有公开资料」",
                "⚠ 地区只能到省（抖音主页不给 IP 属地）；补资料用「没在监控」的空闲账号执行",
            ]),
            self._steps_card("筛选与推送", "send", [
                "1. 采集记录页顶部：类型 / 地区（弹窗填，多值逗号分隔）/ 内容包含 / 只看命中",
                "2.「推送筛选结果」= 把当前筛选出的用户一次性推进私信任务",
                "3. 单条操作走右键：复制昵称/抖音号/UID、打开主页、补这个用户的资料、推送、删除",
                "⚠ 没有 secUid/UID 的行推不进私信（定位不到人），推送时会自动跳过并报数",
                "⚠ 同一身份只保留 1 条记录（内容更新为最新，重复数累加）",
            ]),
            self._steps_card("开关都干什么", "list", [
                "AI 挑号：先用营销词筛，再让 DeepSeek 判断账号昵称是不是营销号",
                "AI 判意向：弹幕先过 AI，只留「问价/怎么买/要链接」这类，乱评论直接不收",
                "自动补资料：监控结束按 secUid 补抖音号/UID/地区",
                "自动推私信：命中的线索自动进私信队列（只推命中规则的，不是全部采集数据）",
                "只看命中：采集记录只显示命中获客规则的记录",
                "导入后自动开始：推进私信任务后立刻自动开跑发送（会真发，第一次建议手动点）",
            ]),
            self._steps_card("常见问题", "alert", [
                "昵称显示空的：抖音没给这个用户的昵称，补资料能补回来（补不到就是平台隐藏）",
                "地区是空的：先补资料；补过还没有，就是对方没公开地区",
                "弹幕抓不到：确认账号有登录态、监控窗口没被最小化；报「无 secUid 假用户」会自己停该房间",
                "推送后没发出去：看私信任务里的错误；「主页接口未确认 UID/SecUID」通常是网络/风控",
            ]),
        ]))

        self.stack.addWidget(self._page([
            self._steps_card("实况大屏：任务运行 + 日志都在一页", "list", [
                "1. 任何一个任务一启动，程序自动跳到「实况大屏」并弹一条「已进入实况大屏」",
                "2. 任务卡：任务名、状态、停止/移除、日志数/错误数/运行时长/进度条，卡内显示最近 3 条轨迹",
                "3. 点哪张卡，中间画面就切到哪个任务（实时屏幕流，约 10fps；只读，点不了也输入不了）",
                "4. 右边是日志侧栏：复制 / 导出 / 清空；双击卡片可放大看完整轨迹",
                "5. 「看当前 / 看全部」：看当前只留运行中的，看全部能翻最近两天的历史（选择会记住）",
                "6. 进度条只有评论采集 / 私信任务 / 直播截流有明确总数，其它任务不显示",
            ]),
            self._steps_card("日志留多久、怎么清", "alert", [
                "1. 轨迹写进本地库：保留 1 天、最多 20 万行，超了自动删（启动时和每小时各清一次）",
                "2. 「系统设置 → 日志保留条数」只管界面里能滚动多少行，不影响保留策略",
                "3. 点「清空」= 内存 + 库里同一任务的记录一起删，重启也不会再冒出来",
                "4. 运行中的任务不能删；停掉后再删的卡，切页面/重启都不会再回来（该任务重新启动才回来）",
                "⚠ 关掉软件再打开，昨天跑过的任务卡还在，复盘正好用；想彻底清就点清空",
                "⚠ 页面纯静态没重绘时浏览器不推帧，程序每 3 秒补一张，不会真卡死",
                "⚠ 画面嫌占资源：右上角「隐藏画面」一键关掉，任务和日志照常",
                "⚠ 消息聚合页很吃 CPU：切走或收进托盘会自动冻结渲染，回来再激活",
            ]),
        ]))

        self.stack.addWidget(self._page([
            self._table_card("推荐参数", "参数", [
                ("私信发送间隔", "90 - 200 秒", "低于 60 秒容易撞验证码"),
                ("失败熔断", "连续失败 3 次休息 10 分钟", "默认值就够，别关"),
                ("视频采集上限", "100 - 300 条", "一次别超 500，容易被限速"),
                ("评论采集上限", "500 - 2000 条", "超出时长上限会截断，可续采"),
                ("自动回复间隔", "60 - 120 秒", "太短会触发风控"),
                ("养号视频数量", "30 - 60 条", "再多收益不大"),
            ]),
        ]))

        self.stack.addWidget(self._page([
            self._steps_card("常见问题", "alert", [
                "验证码：自动验证 3 次不过会停下并弹窗，过完验证后会自动继续采集",
                "提示「已有私信任务运行中」：去私信任务页点停止；那里没有运行中的任务就重启程序",
                "关键词采集一直报「会话失效」：账号管理 → 右键「重置该账号浏览器环境」后重采",
                "私信一直「目标页打开超时」：间隔调长到 150-300 秒，或换网络/代理",
                "账号显示「待人工处理」：账号管理点「重新验证」，过完验证状态自动恢复",
                "侧边栏菜单上的红色数字：鼠标停上去会说明具体是哪几项待处理",
                "实况大屏没画面：任务刚起等 1-2 秒；停在最后一帧说明页面在跳转或过验证，不是卡死",
                "实况大屏日志是空的：看右上角是不是「看当前」，它只显示运行中的任务",
            ]),
        ]))

        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.setCurrentRow(0)

    # ------------------------------------------------------------------ 组件

    def _page(self, cards: Sequence[QWidget]) -> QScrollArea:
        """把若干卡片竖着放进一个可滚动区域（右侧只显示一节，内容多时自己滚）。"""
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(10)
        for card in cards:
            layout.addWidget(card)
        layout.addStretch(1)
        area.setWidget(inner)
        return area

    def _card_frame(self, title: str, kind: str) -> Tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(7)
        layout.addLayout(card_head(title, "", kind))
        return frame, layout

    def _steps_card(self, title: str, kind: str, lines: Sequence[str]) -> QFrame:
        frame, layout = self._card_frame(title, kind)
        for line in lines:
            label = QLabel(line)
            label.setObjectName("guideLine")
            label.setWordWrap(True)
            layout.addWidget(label)
        return frame

    def _table_card(
        self,
        title: str,
        kind: str,
        rows: Sequence[Tuple[str, str, str]],
    ) -> QFrame:
        frame, layout = self._card_frame(title, kind)
        for name, value, note in rows:
            row = QHBoxLayout()
            row.setSpacing(10)
            name_label = QLabel(name)
            name_label.setObjectName("guideLine")
            name_label.setFixedWidth(130)
            value_label = QLabel(value)
            value_label.setObjectName("guideValue")
            value_label.setFixedWidth(220)
            note_label = QLabel(note)
            note_label.setObjectName("guideNote")
            note_label.setWordWrap(True)
            row.addWidget(name_label)
            row.addWidget(value_label)
            row.addWidget(note_label, 1)
            layout.addLayout(row)
        return frame
