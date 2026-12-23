# 安全说明

## 密钥

不要把 OKX API Key、Secret 或 Passphrase 提交到仓库。

- 根目录 `.env`
- `accounts/*.env`（模板 `accounts/_example.env` 除外）
- 账户状态 `runs/accounts/`

这些路径已写入 `.gitignore`。

## 建议权限

给 API Key 只开通交易所需权限，不要开通提现。实盘下单前确认 `CONFIRM_LIVE=yes`。

## 报告

如果发现密钥被误提交，请立即在 OKX 撤销该密钥，并删除仓库中的对应文件。
