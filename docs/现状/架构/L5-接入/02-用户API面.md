# 用户 API 面：32 个路由，一套归属校验

> **验证时间** 2026-12-01 ｜ **复验** `grep -c "include_router" backend/app/main.py`

## 它做到什么

把 32 组路由挂到 FastAPI，并保证每个接口都做同一套事：鉴权 → 参数校验 → 归属校验 → 业务。

## 内部架构：4 个实体

| 实体 | 职责 | 位置 |
|---|---|---|
| 路由注册 | `main.py` 32 处 `include_router` | `main.py` |
| `pagination_params` | 统一分页参数 | `deps.py:44` |
| `uuid4_str` | 路径参数校验（非 uuid → 422） | `:56` |
| `load_owned_entity` / `load_alive_content` | 归属 + 软删 | `:283/332` |

## 内部运转步骤

```
① 请求进路由
② 依赖链：get_db → get_current_user → 参数校验
③ 路径 id：uuid4_str 校验格式，非法直接 422（不查库）
④ 取实体：load_owned_entity（归属） / load_alive_content（软删）
⑤ 业务处理 → ApiResponse 包装
```

## 机制一：格式校验先于查库

非法 uuid 直接 422，不落到数据库。省一次查询，也避免拿非法输入探测。

## 机制二：归属校验只有一份

`load_owned_entity` 是所有“按 id 取实体”的统一入口。

这是防越权的关键：一处写错，全站泄露；一处修好，全站生效。

## 机制三：软删过滤只有一份

`load_alive_content` + `alive_clause`（L0 `query_helpers`）是软删过滤的唯一写法。

## 32 组路由大致分四类

| 类 | 例子 |
|---|---|
| 内容 | contents / trash / favorites / media / thumbnails |
| 记忆与画像 | profile_sensitive / events / search / classify / corrections |
| 对话与陪伴 | guard_api / echo / interview / asr |
| 系统 | auth / sync / export / trust |

## 业界对照

| 做法 | 常见实现 | 我们 |
|---|---|---|
| 归属校验 | 每个端点自己写 | 统一 helper |
| 非法 id | 查库后 404 | 先 422 |
| 软删 | 各自加条件 | 统一 clause |

## 缺陷

1. **32 组路由无总览文档**：新人只能靠 `main.py` 一个个看。
2. **`include_in_schema=False` 的端点不在这份清单里**：内部端点容易被漏。
