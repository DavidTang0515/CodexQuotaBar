# 0.4.4 统计可靠性修复

## 问题与修复

旧索引器对已采集文件遇到任何解析问题就保留整文件旧统计。长会话含超大消息时，后续有效 Token 因此无法入库。

新版按记录容错，安全跳过超大消息，保留可确认的增量；完整前缀可提交，末尾半行下次补读。增量游标与事件在同一事务提交，重复扫描不会重计。

遇到可能包含用量的坏记录时，不把缺失区间全部归属到下一条记录的日期或模型，而是重新建立累计计数基线并标记部分覆盖。因此数值可能是保守的已确认用量，不代表账号全量用量。

新增游标表为附加迁移，保留旧统计。源文件不在本机时保留历史索引；新出现的同会话副本报告歧义，避免直接叠加。文件截断、替换及可检测的重写触发重新扫描。

## 状态与更新间隔

| 情况 | 表现 |
| --- | --- |
| 完整读取且无消耗 | 0 |
| 部分读取且未确认用量 | -- |
| 部分读取且已有有效用量 | 显示数值，标注部分记录及扫描时间 |
| 刷新失败 | 保留旧值，提示上次数据 |

额度后台60秒、菜单或详情可见时15秒刷新。Token后台300秒、用量菜单可见时60秒刷新。手动刷新会请求两者，已有同类请求时合并。

## 额度趋势

- 重置时间转换为日期，允许与周期锚点相差5秒；不会把逐次漂移无限串成同一周期。
- 只计算最新周期内有效观测区间，额度上升不算消耗，缺失重置时间不视为同周期。
- 5h至少有10分钟、7d至少有2小时有效覆盖；相邻采样超过5分钟的缺口不计入连续观测。
- 最新数据超过3分钟则等待更新。近期未观察到下降、样本不足和数据过期分别展示。
- 可用时长只在数据新鲜且覆盖合格时按近期速率估算；单位为百分点，不是Token。

## 验证

```bash
python3 script/test.py
mkdir -p native/build-statistics-checks/module-cache
swiftc -D UI_TESTING native/HelperRunner.swift native/CodexQuotaBar.swift \
  native/statistics_behavior_harness.swift \
  -module-cache-path native/build-statistics-checks/module-cache \
  -o native/build-statistics-checks/statistics-harness \
  -framework AppKit -framework ServiceManagement -lsqlite3
CODEX_QUOTA_BAR_SUPPORT_DIR="$(mktemp -d /private/tmp/cqb-statistics.XXXXXX)" \
  native/build-statistics-checks/statistics-harness
```

本次通过50项Python测试、原生趋势与显示状态断言、刷新集成、真实NSMenu tracking、构建及签名校验。另在隔离索引对真实日志固定前缀逐事件对账，并确认本机新应用恢复入库。

原生GUI回归需要图形登录环境和明确的PASS输出。测试夹具保留在临时目录。验证不代表长期耗电、所有网络/睡眠场景或用户桌面全部指针操作已测试。

增量读取假设源日志按追加写入；文件身份与边界指纹不是全文件防篡改校验。部分历史源缺失或不可解析时仍会提示部分覆盖，不承诺恢复本机不存在的记录。
