"""Built-in demo content for channel partners and pre-sales demos.

The demo workspace is ordinary data: it lives in the same SQLite database and
uses the same ingestion pipeline as customer documents, so deleting it is just
a regular workspace delete. It never overwrites or modifies existing documents.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List

from .workspaces import Workspace, create_workspace, list_workspaces

DEMO_WORKSPACE_NAME = "演示知识库"
DEMO_WORKSPACE_DESCRIPTION = "内置演示数据（可删除）"

SAMPLE_QUESTIONS = [
    "员工入职满一年有几天年假？",
    "经理出差去上海住宿标准是多少？",
    "公司电脑密码最少几位，多久换一次？",
    "实习生能不能申请住房补贴？",  # 演示拒答：文档里没写
]


@dataclass(frozen=True)
class DemoDocument:
    filename: str
    title: str
    text: str


DEMO_DOCUMENTS: List[DemoDocument] = [
    DemoDocument(
        filename="员工手册_演示版.md",
        title="员工手册（演示版）",
        text="""# 员工手册（演示版）

本手册适用于公司全体正式员工与试用期员工，用于演示内部制度问答。

## 年假

员工入职满一年后可享受带薪年假。入职满一年不满三年的，每年 5 天；满三年不满十年的，每年 10 天；满十年及以上的，每年 15 天。年假以自然年为单位计算，当年度未休完的年假可以延至次年第一季度，逾期作废。

## 病假

员工因病需要休息的，应当向直属主管报备，并在返岗后 3 个工作日内提交医院出具的病假证明。连续病假超过 3 天的，需要提交二级及以上医院证明。

## 加班与调休

工作日加班需提前在系统中提交加班申请，经直属主管批准后生效。加班时长可以等额申请调休，调休需在加班发生之日起 6 个月内使用。周末加班原则上安排调休，法定节假日加班按国家规定支付加班工资。

## 远程办公

员工每月最多可申请 4 天远程办公，需提前一天在系统中提出申请并获得直属主管批准。远程办公期间应保持通讯畅通，并按时参加团队例会。涉及客户现场、财务付款或数据导出的岗位不适用远程办公，具体以部门规定为准。

## 试用期

试用期一般为 3 个月。试用期员工享有与正式员工相同的考勤和办公安全要求，但不享有带薪年假。试用期考核合格后转为正式员工，年假从转正之日起计算。
""",
    ),
    DemoDocument(
        filename="差旅报销制度_演示版.md",
        title="差旅报销制度（演示版）",
        text="""# 差旅报销制度（演示版）

本制度适用于员工因公出差产生的交通、住宿、伙食与招待费用。所有费用需凭合法有效发票报销。

## 住宿标准

一线城市（北京、上海、广州、深圳）住宿标准：普通员工每人每晚 350 元，经理每人每晚 450 元，总监及以上每人每晚 600 元。其他城市住宿标准：普通员工每人每晚 250 元，经理每人每晚 350 元，总监及以上每人每晚 450 元。超出标准的部分由个人承担，经总经理事前书面批准的除外。

## 交通标准

员工出差乘坐高铁原则上选择二等座；乘坐飞机原则上选择经济舱。经理及以上可乘坐高铁一等座。市内交通凭票据实报实销，单次超过 100 元的网约车费用需在报销单中说明事由。

## 伙食补贴

出差期间伙食补贴按每人每天 100 元包干发放，不再另行报销餐费。当天往返不足 12 小时的按半天 50 元发放。

## 招待费

因公招待客户需提前填写招待申请并说明对象、人数和事由。招待费按人均不超过 200 元、单次总额不超过 800 元的标准执行；超过标准的需经总经理批准。

## 报销时限

费用发生后应在 30 天内提交报销申请，跨月费用不得晚于次月最后一个工作日提交。报销单需附发票和审批记录，财务在收到完整材料后 5 个工作日内完成审核。
""",
    ),
    DemoDocument(
        filename="IT安全规范_演示版.md",
        title="IT 安全规范（演示版）",
        text="""# IT 安全规范（演示版）

本规范适用于所有使用公司网络、设备与业务系统的员工、外包人员和实习生。

## 账号与密码

公司电脑和业务系统密码长度不得少于 12 位，必须包含大小写字母、数字和特殊字符，并每 90 天更换一次。禁止在多个系统使用相同密码，禁止把密码写在便利贴或共享文档中。所有业务系统必须开启二次验证。

## 设备管理

公司配发的笔记本需开启全盘加密和自动锁屏，锁屏等待时间不超过 5 分钟。禁止安装来源不明的软件，禁止关闭杀毒软件和终端管理客户端。设备遗失或被盗后应在 1 小时内向 IT 部门报告。

## 数据外发

客户名单、合同、财务数据和源代码属于公司机密数据，禁止上传到个人网盘、个人邮箱或未经批准的第三方 AI 服务。因业务需要向外部发送机密数据的，需通过加密压缩发送并事先获得直属主管和信息安全负责人的书面批准。

## 离职与权限回收

员工提出离职后，直属主管应在 1 个工作日内通知 IT 部门。IT 部门在离职手续办理当天回收账号、门禁卡和公司设备，并冻结相关业务系统权限。外包人员合同结束后权限同步回收。

## 安全事件报告

发现钓鱼邮件、账号异常登录、病毒告警或数据泄露迹象时，应立即断开可疑连接并联系 IT 部门，不得自行删除日志或隐瞒事件。
""",
    ),
]


def find_or_create_demo_workspace(db) -> tuple[Workspace, bool]:
    """Return the built-in demo workspace, creating it only when missing."""
    for ws in list_workspaces(db):
        if ws.name == DEMO_WORKSPACE_NAME and ws.description == DEMO_WORKSPACE_DESCRIPTION:
            return ws, False
    names = {ws.name for ws in list_workspaces(db)}
    name = DEMO_WORKSPACE_NAME
    n = 2
    while name in names:
        name = f"{DEMO_WORKSPACE_NAME} {n}"
        n += 1
    return create_workspace(db, name, DEMO_WORKSPACE_DESCRIPTION), True