/** 财务管理：统一汇聚「合同一览与财务执行（回款/开票/质保金）」与「合同文档管理」。 */
import { useState } from "react";
import { useAuth } from "../auth";
import { PageHead } from "../ui";
import Contracts from "./Contracts";
import Execution from "./Execution";

export default function FinanceHub() {
  const { can } = useAuth();
  const canExec = can("order.access") || can("finance.read") || can("project.read");
  const canDoc = can("contract.doc");
  const [tab, setTab] = useState<"execution" | "contracts">(canExec ? "execution" : "contracts");
  return (
    <>
      <PageHead k="FINANCE & CONTRACTS" title="财务管理" sub="合同一览、订单确认、实收回款、开票流水、质保金到期跟踪与正式合同文档" />
      <div className="tabbar" style={{ marginBottom: 14 }}>
        {canExec && <button className={tab === "execution" ? "active" : ""} onClick={() => setTab("execution")}>合同一览与回款 / 开票 / 质保金</button>}
        {canDoc && <button className={tab === "contracts" ? "active" : ""} onClick={() => setTab("contracts")}>正式合同文档管理</button>}
      </div>
      {tab === "execution" && canExec ? <Execution embedded /> : <Contracts embedded />}
    </>
  );
}
