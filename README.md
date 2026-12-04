# sre-incident-evidence-preservation-validator

验证事故证据保全、过期和访问权限。

> **注意：本项目中所有证据路径（如 `/sim/incident-a/app.log`）均为模拟路径，
> 仅用于状态机演算与测试，不对应任何真实文件，也不会读写真实文件系统。**

## 背景

事故结束后清理器自动清理日志和截图，但监管保留要求尚未到期；另一事故又
引用了同一证据，而清理器只按时间判断，删除后无法复核。本工具用状态机建模
证据保全生命周期，提前发现误删、访问违规并给出恢复顺序。

## 环境

- Python 3.8.2（仅标准库，无第三方依赖）

## 模型

输入（`preservation.models`）：

- `Evidence`：证据对象（模拟路径、创建时间、密级）
- `Incident`：事故（打开/关闭时间、密级）
- `RetentionPolicy` / `RetentionExtension`：保留策略与保留延长（监管延期）
- `Reference`：事故对证据的引用（多对多，支持多事故共享证据）
- `AccessPermission`：访问主体授权（密级、有效期）
- `CleanupEvent`：清理事件，`mode="time_only"` 复现只按自身事故时间判断的
  旧清理器；`mode="reference_aware"` 会复查全局保留窗口并退让

状态机（`preservation.state_machine`）：

```
PRESERVED -> EXPIRED -> DELETED
EXPIRED   -> HELD      (保留延长生效)
HELD      -> EXPIRED   (延长到期)
DELETED   -> PRESERVED (误删恢复)
```

竞争处理：同一时间戳下，保留延长与新引用先于清理事件生效（保留优先）；
对同一证据的重复清理，事件 ID 小者获胜，其余记为 `RaceConflict`。

## 输出（`PreservationReport`）

- `objects`：每个证据的可保留范围 `[retain_from, retain_until]`
  （`retain_until=None` 表示引用事故未关闭，无限期保留）与访问主体列表
- `mistaken_deletions`：误删对象（删除时仍有事故在保留期内）
- `access_violations`：访问违规（`retention_overflow` 授权超出保留期、
  `uncleared_subject` 密级不足、`deleted_access` 删除后仍可访问）
- `race_conflicts`：删除竞争（重复删除等）
- `recovery_order`：恢复顺序（阻断事故多者优先，无限期保留最急，ID 兜底）

## 运行测试

```bash
python -m unittest discover -s tests -v
```

覆盖：共享引用（`tests/test_shared_references.py`）、
策略延长（`tests/test_retention_extension.py`）、
清理竞争（`tests/test_cleanup_race.py`）。

## 示例

```python
from datetime import datetime, timedelta
from preservation import (
    CleanupEvent, Evidence, Incident, PreservationValidator,
    Reference, RetentionPolicy,
)

t0 = datetime(2026, 1, 1)
evidence = [Evidence("EV-1", "/sim/incident-a/screenshot-01.png", t0)]  # 模拟路径
incidents = [
    Incident("INC-A", opened_at=t0, closed_at=t0 + timedelta(days=10)),
    Incident("INC-B", opened_at=t0, closed_at=t0 + timedelta(days=40)),
]
policies = [
    RetentionPolicy("POL-A", "INC-A", retain_days=30),
    RetentionPolicy("POL-B", "INC-B", retain_days=90),
]
references = [
    Reference("INC-A", "EV-1", t0),
    Reference("INC-B", "EV-1", t0),  # 多事故共享同一证据
]
cleanup = [CleanupEvent("CL-1", "EV-1", "INC-A", "cleaner-bot",
                        t0 + timedelta(days=41))]  # 只按 INC-A 时间判断

report = PreservationValidator(
    evidence, incidents, policies, references, [], cleanup
).validate()

print(report.mistaken_deletions)  # EV-1 被误删（INC-B 保留到第 130 天）
print(report.recovery_order)      # ['EV-1']
```
