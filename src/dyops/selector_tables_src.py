"""选择器明文库 —— 只在源码环境存在，打包产物里不含本文件。

`selector_tables.py`（密文）由 `tools/build_selector_tables.py` 从这里生成。
改了这里的任何一条，都要重新生成密文并更新远程变量 `dyops.key` 对应关系，
否则线上客户端解出来还是旧选择器。

别名规则：`<前缀>.<用途>`，前缀决定归哪张表
- `pm.*` → PRIVATE_MESSAGE（私信发送、自动回复、发送后校验）
- `cl.*` → COLLECT（视频/评论采集）
- `nu.*` → NURTURE（养号动作）
"""

PRIVATE_MESSAGE = {
    # ---- 会话面板 ----
    "pm.dialog": "[data-e2e='im-dialog']",
    "pm.loading": "[class*='commonPageLoading'], [data-e2e='im-loading']",
    "pm.msg_input": "[data-e2e='msg-input']",
    "pm.editor": "[data-e2e='msg-input'] [contenteditable='true']",
    "pm.editor_textarea": "[data-e2e='msg-input'] textarea",
    "pm.editor_placeholder": "textarea[placeholder*='发送']",
    "pm.send_btn": ".e2e-send-msg-btn",
    "pm.send_btn_svg": "svg.e2e-send-msg-btn, .e2e-send-msg-btn",
    "pm.titlebar": "[class*='StackTitleBarrightArea'] > svg",
    "pm.close_primary": "[data-e2e='im-dialog'] [class*='closeImPage']",
    "pm.close_secondary": (
        "[data-e2e='im-dialog'] [class*='RightPanelHeader'] [class*='close']"
    ),
    # 进入私信面板的按钮文案（get_by_role 用）
    "pm.entry_label": "私信",
    # ---- 会话列表（自动回复） ----
    "pm.row": "[data-e2e='conversation-item']",
    "pm.row_title": "[class~='conversationConversationItemtitle']",
    "pm.row_snippet": (
        "[class~='ConversationItemHinttextBox'], [class~='ConversationItemDesc"
        "hintWrapper']"
    ),
    "pm.row_time": "[class~='ConversationItemTagNextToTitletimeStr']",
    "pm.row_unread": "[class*='ConversationItemUnReadCount']",
    "pm.stranger_box": "[class*='conversationStrangerBoxwrapper']",
    "pm.stranger_list": "[class*='conversationStrangerConversationList']",
    "pm.chat_list": "[class*='conversationConversationList']",
    "pm.row_area2": "[class*='rowArea2']",
    "pm.message_list": "[class~='messageMessageListlist']",
    "pm.message_wrapper": "[class*='messageMessageListwrapper']",
    "pm.message_bubble": (
        "[class~='MessageItemTextcontainer'], [class~='MessageItemImagecontainer']"
    ),
    # ---- 会话身份识别 ----
    "pm.header": (
        "[class*='RightPanelHeader'], [class*='rightPanelHeader'], "
        "[class*='ConversationHeader'], [class*='conversationHeader'], "
        "[class*='StackChatHeaderinfoContainer'], "
        "[data-e2e='conversation-header'], [data-e2e='im-header']"
    ),
    "pm.active": (
        "[class*='ConversationItemwrapper'][aria-selected='true'], "
        "[class*='ConversationItemwrapper'][data-state='active'], "
        "[data-e2e='conversation-item'][aria-selected='true'], "
        "[data-e2e='conversation-item'][data-state='active']"
    ),
    "pm.chat_scope": (
        "a[href*='/user/'], [data-uid], [data-user-id], "
        "[data-sec-uid], [data-sec-user-id]"
    ),
    # ---- 目标主页作品列表（点赞/收藏定位用） ----
    "pm.post_list": "[data-e2e='user-post-list']",
    "pm.post_count": "[data-e2e='user-post-list'] li",
    "pm.post_links": "[data-e2e='user-post-list'] a",
    "pm.post_link": "a[href]",
    "pm.post_item_1": "[data-e2e='user-post-list'] a",
    "pm.post_item_2": "[data-e2e='user-post-list'] li",
    "pm.post_item_3": "[data-e2e='user-tab-post'] a",
    "pm.post_item_4": "[data-e2e='scroll-list'] a",
    # ---- 作品页动作控件 ----
    "pm.share_icon": "[data-e2e='video-share-icon-container']",
    "pm.follow_1": "[data-e2e='user-info-follow-btn']",
    "pm.follow_2": "[data-e2e='user-follow-button']",
    "pm.like_video": "[data-e2e='video-player-digg']",
    "pm.like_note": "[data-e2e='note-player-digg']",
    "pm.favorite_video": "[data-e2e='video-player-collect']",
    "pm.favorite_note": "[data-e2e='note-player-collect']",
    # ---- 发送前后的人工校验 / 登录拦截 ----
    "pm.body": "body",
    "pm.toast": "[class*=toast],[class*=Toast],[role=alert]",
    "pm.login_dialog": "[data-e2e='login-dialog'], [data-e2e='login-modal']",
    "pm.trust_login": (
        ".trust-login-dialog-mask,.trust-login-dialog,[class*='trust-login-dialog']"
    ),
    "pm.captcha": (
        "#captcha_container, #vc_captcha_box, #captcha_verify_image, "
        "#nocaptcha-container, [id*='nocaptcha'], [class*='nocaptcha'], "
        ".secsdk-captcha-wrapper, [class*='captcha-verify'], "
        "[class*='captcha_verify'], [class*='captcha_verify_container'], "
        "[data-e2e='captcha']"
    ),
    "pm.captcha_media": "img, canvas, input, button, [role='slider']",
    "pm.captcha_slider": (
        "[role='slider'], .secsdk-captcha-drag-icon, [class*='captcha-drag']"
    ),
    "pm.slider_markers": (
        "[class*='slide'], [class*='slider'], [class*='drag'], "
        "#captcha_verify_image, [class*='captcha_verify_image'], "
        "[class*='captcha-verify-image'], .secsdk-captcha-drag-wrapper"
    ),
    "pm.challenge_clip": (
        "#captcha_container,#vc_captcha_box,#captcha_verify_image,"
        ".secsdk-captcha-wrapper,[class*='captcha-verify'],"
        "[class*='captcha_verify'],[data-e2e='captcha']"
    ),
}

COLLECT = {
    # ---- 视频/评论采集 ----
    "cl.login_button": "[data-e2e='login-button']",
    "cl.comment_icon": "[data-e2e='comment-icon']",
    "cl.comment_button": "[data-e2e='video-comment'], [data-e2e='comment-button']",
    "cl.comment_aria_button": "[role='button'][aria-label*='评论']",
    "cl.comment_button_label": "button[aria-label*='评论'], button[title*='评论']",
    "cl.comment_region": (
        "[data-e2e='comment-list'], [data-e2e='comment-container'], "
        "[class*='comment-list']"
    ),
}

NURTURE = {
    # ---- 养号：作者页、关键词搜索结果、互动按钮 ----
    "nu.profile_link_1": "[data-e2e='video-author-link']",
    "nu.profile_link_2": "[data-e2e='user-info'] a[href*='/user/']",
    "nu.profile_link_3": "[data-e2e='author-avatar']",
    "nu.profile_link_4": "a[href*='/user/']",
    "nu.search_result_1": "div.search-result-card",
    "nu.search_result_2": "[class*='search-result-card']",
    "nu.search_result_3": "[data-e2e='scroll-item'] a[href*='/video/']",
    "nu.search_result_4": "li[data-e2e='search-result-item'] a[href*='/video/']",
    "nu.search_result_5": "a[href*='/video/']",
    "nu.like_1": "[data-e2e='video-player-like']",
    "nu.like_2": "[data-e2e='browse-like']",
    "nu.like_3": "[data-e2e='detail-like']",
    "nu.like_4": "[data-e2e='feed-like-icon']",
    "nu.like_5": "[data-e2e*='like']",
    "nu.like_6": "[data-e2e*='digg']",
    "nu.collect_1": "[data-e2e='video-player-collect']",
    "nu.collect_2": "[data-e2e='browse-collect']",
    "nu.collect_3": "[data-e2e='detail-collect']",
    "nu.collect_4": "[data-e2e='feed-collect-icon']",
    "nu.collect_5": "[data-e2e*='collect']",
    "nu.collect_6": "[data-e2e*='favorite']",
    "nu.comment_1": "[data-e2e='video-player-comment']",
    "nu.comment_2": "[data-e2e='browse-comment']",
    "nu.comment_3": "[data-e2e='feed-comment-icon']",
    "nu.comment_4": "[data-e2e*='comment']",
    "nu.comment_panel_1": "[data-e2e='comment-list']",
    "nu.comment_panel_2": "[class*='comment-list']",
    "nu.comment_panel_3": "[class*='CommentList']",
    "nu.comment_panel_4": "[class*='comment-main']",
    "nu.comment_panel_5": "[class*='commentContainer']",
}
