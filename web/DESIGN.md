# AlphaStation 前端设计规范

工作台采用浅色主题。首页负责发起研究和选择工作区，对话页并排呈现回答和证据，任务中心负责查看执行记录与处理异常。用户在研究面板中切换视图时，保留当前会话和输入草稿。

## 视觉规范

颜色、字体、圆角、阴影和页面间距集中在 [tokens.css](src/styles/tokens.css)。新增页面优先使用下列语义变量。

| 用途 | 变量 | 使用方式 |
| --- | --- | --- |
| 页面与内容 | `--bg`、`--panel`、`--panel-soft` | 浅灰蓝画布、白色内容层、次级区域 |
| 文字 | `--ink`、`--ink-2`、`--muted` | 标题和正文、操作项、辅助信息 |
| 操作 | `--accent`、`--accent-deep`、`--accent-soft` | 主操作、悬停和选中状态 |
| 边界 | `--line`、`--line-soft`、`--line-strong` | 卡片、行分隔、输入控件 |
| 间距 | `--gutter`、`--gap` | 响应式页边距与分栏间距，组件内部按 4 px 倍数组织 |
| 排版 | `--sans`、`--mono` | 中文正文和数据表使用无衬线字，技术标识和代码使用等宽字。数值使用等宽数字 |

状态使用文字和颜色共同表达。成功用绿色，执行中用蓝色，等待用户处理用琥珀色，失败或阻断用红色，未执行用灰色。这些颜色只表达流程状态。金融数据保留原始符号、单位和时点。

## 组件与交互

- [ui.tsx](src/components/ui.tsx) 提供 Brand、IconButton、StatusBadge、EmptyState、Skeleton、Modal、Drawer 和 toast。图标来自 [icons.tsx](src/components/icons.tsx)，纯图标按钮需提供可读名称。
- 首页和任务中心共用 [CreatePlan](src/pages/CreatePlan.tsx)。[PromptIdeas](src/components/PromptIdeas.tsx) 只填入文本。切换工作区会清空当前研究附带的文件选择。
- [Planning.tsx](src/pages/Planning.tsx) 中的 PlanProgress 和 TaskSteps 共用步骤状态。进度表示已成功的步骤数与当前总步骤数，没有步骤时不估算百分比。工具调用、证据可用性、审核和交付状态分别展示。
- [ResearchPane](src/pages/ResearchPane.tsx) 通过方向键、Home 和 End 切换标签。引用从回答、工具调用、成果或审核项进入，保留结果版本或回合上下文。
- 全局搜索支持 Ctrl/Cmd + K。研究目标支持 Ctrl/Cmd + Enter 提交。对话输入框用 Enter 发送、Shift + Enter 换行，输入法组词期间保留 Enter。
- 窗口宽度不超过 900 px 时导航改为抽屉，不超过 820 px 时对话与研究面板切换显示。宽表在表格容器内滚动。弹窗支持 Esc，关闭后焦点返回触发控件。

## 验证

在 web 目录执行 `npm test` 和 `npm run build`。浏览器检查覆盖 375、768、1024 和 1440 px，重点核对长标题、空工作区、执行中任务、引用返回、阻断反馈及键盘焦点。模拟接口只验证界面行为，真实取数与交付需另行联调。
