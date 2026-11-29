import type { ChatCapabilitiesOut, ChatCapabilityToolOut } from "@sa/api-client";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { LoadingState } from "../../components/ui/spinner";

/**
 * 能力介绍弹窗（API-120）：工具列表表格 + 后端配置的建议提问。
 * 点击任一示例问法会把文案写入/覆盖对话输入框（由父组件统一处理）。
 */
export function CapabilityDialog({
  open,
  data,
  error,
  onOpenChange,
  onSelectPrompt,
}: {
  open: boolean;
  data: ChatCapabilitiesOut | null;
  error: string | null;
  onOpenChange: (open: boolean) => void;
  onSelectPrompt: (text: string) => void;
}) {
  const suggestions = data?.suggestions ?? [];
  const tools = data?.tools ?? [];

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="sa-cap-dialog"
        overlayClassName="sa-cap-overlay"
        aria-describedby="sa-cap-desc"
        style={{
          maxWidth: "min(760px, calc(100vw - 2rem))",
          // 星星助手悬浮框自身是 --z-command；能力介绍必须盖在它之上。
          zIndex: "calc(var(--z-command) + 1)",
        }}
      >
        <DialogHeader>
          <DialogTitle>能力介绍</DialogTitle>
          <DialogDescription id="sa-cap-desc">
            星星助手能帮你查什么、怎么问。点击示例问法会直接填入输入框（已有内容会被覆盖）。
          </DialogDescription>
        </DialogHeader>

        {error ? (
          <p className="sa-cap-error" role="alert">
            {error}
          </p>
        ) : !data ? (
          <LoadingState label="正在加载能力介绍…" />
        ) : (
          <>
            {suggestions.length > 0 ? (
              <section className="sa-cap-section" aria-labelledby="sa-cap-suggest-title">
                <h3 id="sa-cap-suggest-title" className="sa-cap-heading">
                  建议提问
                </h3>
                <div className="sa-suggestions">
                  {suggestions.map((text) => (
                    <button
                      key={text}
                      type="button"
                      className="sa-suggestion"
                      onClick={() => onSelectPrompt(text)}
                    >
                      {text}
                    </button>
                  ))}
                </div>
              </section>
            ) : null}

            <section className="sa-cap-section" aria-labelledby="sa-cap-tools-title">
              <h3 id="sa-cap-tools-title" className="sa-cap-heading">
                可用能力
              </h3>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>能力</TableHead>
                    <TableHead>能回答什么</TableHead>
                    <TableHead>示例问法</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {tools.map((tool) => (
                    <CapabilityRow key={tool.tool_id} tool={tool} onSelectPrompt={onSelectPrompt} />
                  ))}
                </TableBody>
              </Table>
            </section>

            <p className="sa-cap-limits">{data.limits.advice_note}</p>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

function CapabilityRow({
  tool,
  onSelectPrompt,
}: {
  tool: ChatCapabilityToolOut;
  onSelectPrompt: (text: string) => void;
}) {
  const examples = tool.user_examples ?? [];
  return (
    <TableRow>
      <TableCell className="sa-cap-tool-title">
        {tool.title}
        {tool.available ? null : <span className="sa-cap-badge">暂未启用</span>}
      </TableCell>
      <TableCell className="sa-cap-tool-answers">{tool.answers}</TableCell>
      <TableCell>
        <div className="sa-cap-examples">
          {examples.map((text) => (
            <button
              key={text}
              type="button"
              className="sa-cap-example"
              onClick={() => onSelectPrompt(text)}
            >
              {text}
            </button>
          ))}
        </div>
      </TableCell>
    </TableRow>
  );
}
