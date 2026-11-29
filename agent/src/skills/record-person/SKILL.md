---
name: record-person
description: 用户说"记一下我妈/我朋友/某某"，或要改已记过的人的称呼、关系时，写进人物档案
---

# 记一个人 / 改一个人

## 做什么
`record_person(...)` 一个工具搞定新建与更新。它内部会先查同名：
`status=exists` 只说明有同名，不一定是同一个人；先问「是刚才说的那位，还是另一个同名的人」。

## 新建（mode="create"）

必填 `display_name`：用户原话里的称呼。

**`relation` 只收英文码**，不要传中文：
`family` / `friend` / `colleague` / `classmate` / `other`
传"母亲""朋友"会 422，工具回"参数不合法"。
中文的"我妈""小姨"放 `kin_term`，不放 `relation`。

其余字段，只填他话里能直接对上的；对不上就不传，**不替他算辈分、不猜亲疏**：
- `closeness`：亲疏强度，只在用户自己给了程度时才填（如"最亲""一般"）；
  **不要开口向用户要分数**，也不要编一个数字
- `side`：直系 / 内 / 外 / 配偶方 / 拟制内 / 不适用
- `generation_delta`：辈分差，只在"我妈""我侄子"这类称呼本身已经说清时才填
- `rank`：排行，用户说了"老三"这类才填
- `type_label`：标签列表，可空

工具没有「确认」这个参数，所以别指望它替你等人点头；仍要先复述，等他说「可以」，再调用。

## 角色卡名字
写入被拒时 `status=rejected`，reason 指向角色卡名字。
转述"这是角色卡名字，不算生活里的人"；用户坚持"我生活里真有同名的人"，
才带 `confirmed_real_person=true` 重试——**这个参数只在 create 分支生效**。
不要背角色卡名单，名单由应用维护。

## 更新（mode="update"）

必须带 `person_id`，且只传用户明确要改的字段；没提到的字段不动。
不能靠 update 新建人。改完用他自己的说法把改后的样子复述一遍；不念字段名、不念英文码、不输出 `person_id`。
update 撞角色卡名字时改不了名，只能让用户换称呼。

## 返回值怎么读
- `status=ok`：写入了，含 `person_id` 与 `effective_state`。
- `status=exists`：同名已存在，去问用户要不要改。
- `status=rejected`：**没写入**，reason 说明原因。
