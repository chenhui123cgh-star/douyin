"""Strong identity evidence from the active chat, never from nickname alone."""
from __future__ import annotations

from urllib.parse import urlsplit, unquote


HEADER_SELECTOR = (
    "[class*='RightPanelHeader'], [class*='rightPanelHeader'], "
    "[class*='ConversationHeader'], [class*='conversationHeader'], "
    "[class*='StackChatHeaderinfoContainer'], "
    "[data-e2e='conversation-header'], [data-e2e='im-header']"
)
ACTIVE_SELECTOR = (
    "[class*='ConversationItemwrapper'][aria-selected='true'], "
    "[class*='ConversationItemwrapper'][data-state='active'], "
    "[data-e2e='conversation-item'][aria-selected='true'], "
    "[data-e2e='conversation-item'][data-state='active']"
)


def href_identity(href, target, origin):
    parsed = urlsplit(href)
    if parsed.scheme and parsed.scheme not in ("http", "https"):
        return "conflict"
    if parsed.netloc and parsed.netloc != urlsplit(origin).netloc:
        return "conflict"
    path = unquote(parsed.path).rstrip("/")
    if any(value and path in ("/user/" + str(value), "/user/profile/" + str(value))
           for value in (target.get("sec_uid"), target.get("uid"))):
        return "matched"
    return "conflict" if "/user/" in path else "missing"


def evaluate_chat_evidence(evidence, target, origin):
    """Every known field must agree. Any header conflict overrides a matching row."""
    matched, conflict = 0, 0
    for item in evidence:
        if item.get("kind") == "href":
            result = href_identity(item["value"], target, origin)
        else:
            field = item.get("kind")
            if field not in ("uid", "sec_uid") or not target.get(field):
                continue
            result = "matched" if str(item["value"]) == str(target[field]) else "conflict"
        matched += result == "matched"
        conflict += result == "conflict"
    return {"ok": bool(matched) and not conflict, "matched": matched, "conflicts": conflict,
            "reason": "mismatch" if conflict else ("matched" if matched else "missing")}


def read_chat_scope(scope, source, visible):
    evidence = []
    for root in visible(scope):
        nodes = [root] + visible(root.locator(
            "a[href*='/user/'], [data-uid], [data-user-id], [data-sec-uid], [data-sec-user-id]"
        ))
        for node in nodes[:50]:
            href = node.get_attribute("href")
            if href and "/user/" in href:
                evidence.append({"kind": "href", "value": href, "source": source})
            for kind, attrs in (
                ("uid", ("data-uid", "data-user-id")),
                ("sec_uid", ("data-sec-uid", "data-sec-user-id")),
            ):
                for attr in attrs:
                    value = node.get_attribute(attr)
                    if value:
                        evidence.append({"kind": kind, "value": value, "source": source})
    return evidence


def collect_chat_evidence(dialog, visible):
    # A header frequently uses an avatar div with data-user-id rather than an anchor.
    # Only descendants of a known header or one uniquely selected conversation count.
    headers = dialog.locator(HEADER_SELECTOR)
    evidence = read_chat_scope(headers, "header", visible)
    selected = dialog.locator(ACTIVE_SELECTOR)
    if len(visible(selected)) == 1:
        evidence.extend(read_chat_scope(selected, "active_conversation", visible))
    # Current stack-layout IM renders no recipient data-* or profile link.
    # The input component's *current* conversation is a stronger source than
    # the background profile URL or the mere presence of a row in the list.
    # Bound this to one visible input and its nearest component ancestors;
    # never search global React state, sender uInfo, message lists or callbacks.
    inputs = visible(dialog.locator("[data-e2e='msg-input']"))
    if len(inputs) == 1:
        evidence.extend(inputs[0].evaluate("""el => {
            const key = Object.keys(el).find(k => k.startsWith('__reactFiber$'));
            let fiber = key && el[key]; const evidence = [];
            for (let depth=0; fiber && depth<5; depth++,fiber=fiber.return) {
                // A DOM fiber pointer may still reference an alternate during
                // a conversation switch. Conflicting old/new identities must
                // block submission, not silently bless the stale recipient.
                for (const node of [fiber, fiber.alternate]) {
                    const conversation = node && node.memoizedProps && node.memoizedProps.curConversation;
                    if (!conversation || typeof conversation !== 'object') continue;
                    try {
                        const value = conversation.toParticipantSecUserId;
                        if (typeof value === 'string' && value)
                            evidence.push({kind:'sec_uid',value,source:'active_input_conversation'});
                    } catch (_) { /* Unrecognised getter: no identity proof. */ }
                }
            }
            return evidence;
        }"""))
    return evidence
