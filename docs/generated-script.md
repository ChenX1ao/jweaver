# 生成的脚本长什么样

`jw generate` 产出的脚本是给想看细节的人和 AI 看的。下面是**真实生成**的片段（录制 `https://example.com/`，点击 “Learn more”，关键节点「打开示例链接」；演示端口为 `9899`，默认是 `9821`）：

```python
CDP_ENDPOINT = 'http://127.0.0.1:9899'
BASE_URL = 'https://example.com/'
START_URL = 'https://example.com/'
TIMEOUT_MS = 10_000
HEADLESS = False
WAIT_MIN = 0.1
WAIT_MAX = 0.3
ARTIFACTS_DIR = Path(__file__).resolve().parent / "artifacts" / time.strftime("%Y%m%d_%H%M%S")
SECRET_ENV = {}
DIALOGS = []
CHECKPOINTS = []
DESCRIPTIONS = {}


def step_02(pages, context):
    # 步骤 2：点击「Learn more」  (seq=14, 17:02:06)
    page = ensure_page(pages, context, 'p1')
    target = wait_for_selector(page, [
        ('role', 'link', 'Learn more'),
        ('text', 'Learn more', ''),
        ('css', 'a[href="https://iana.org/help/example-domains"]', ''),
        ('xpath', '//html/body[1]/a[1]', ''),
    ])
    human_wait(page)
    target.click()


def step_03(pages, context):
    # 步骤 3：关键节点「打开示例链接」  (seq=17, 17:02:07)
    page = ensure_page(pages, context, 'p1')
    checkpoint(page, '打开示例链接',
               expected_url='https://www.iana.org/help/example-domains',
               expected_title='Example Domains')
```

脚本特点：

- 顶部配置块：`CDP_ENDPOINT`、`BASE_URL`（站点地址，不含查询参数和 `#` 路由，只作参考）、`START_URL`（第 1 步打开的起始页，保留录制时的 `#` 路由）、`TIMEOUT_MS`、`HEADLESS`、随机等待上下限、产物目录、弹窗清单 `DIALOGS`、关键节点清单 `CHECKPOINTS`、步骤业务描述 `DESCRIPTIONS`、需要从环境变量读取的脱敏输入。
- 单页应用靠网址里 `#` 后面那段区分页面：起始页保留它；录制里不紧跟在操作后两秒内的 `#` 路由变化会生成「导航到」步骤，回放时当前地址（含 `#`，去掉查询参数）不一样就打开它；紧跟在点击之后的路由变化交给下面的退路。
- 每一步先 `wait_for_selector`，按优先级尝试定位符：role+name / label / placeholder / test-id / `data-*` / 可见文本 / 稳定 id / CSS / XPath；每个候选取页面上第一个可见的匹配再等它可见，同名但隐藏的元素（菜单模板之类）不会被误等。
- 点击后页面会跳转的步骤先照原样点击；目标在超时时间内找不到时，直接打开录制时跳转后的地址并打印一行说明，步骤上方的注释会写明这个退路。
- 图标按钮会记下它所属的可点击元素，优先用 role+名称、aria-label、title、`data-testid`、稳定 id 定位；只能靠页面位置或临时浮层（tooltip、popover、dropdown、modal 等 class）定位的步骤在脚本里标「⚠ 定位不稳」，并列在 `jw generate` 输出的 `unstable_steps` 里。
- 名字是「图标按钮」或标了「⚠ 定位不稳」的步骤，脚本里步骤上方会写对应的录制截图路径（例如 `screenshots/step_0016_click.png`），回放跑到这一步时也会打印；`jw generate` 输出里的 `unclear_steps` 是步骤编号到截图路径的对应。
- 配置块里的 `CHECKPOINTS` 按顺序记录每个关键节点的网址、标题和最多 8 段关键文字；文字优先取自录制时关键节点事件里记下的页面可见文字（`visibleLines`），排除日期时间、纯数字和含 3 位以上数字的行，优先取这一段操作新出现的；旧录制没有 `visibleLines` 时退回该节点之前最近的一份 DOM 快照。
- 列表里的点击会记下所在的条目（`tr`、`li`、`[role=row]` 等），步骤名写成「在「某一行」这一行点击「…」」，定位先限定在这一行里再找文字，不会点到别处的同名文字。
- 每步之间有可配置的随机等待，降低被前端动画或限流影响的概率。
- 关键节点先等 URL 和标题对上（最多 `TIMEOUT_MS`）后截图核对；任何一步失败都会截图、打印清晰报错并以非零退出。
- 原生弹窗照录制时的选择回放：`DIALOGS` 按顺序记录每个弹窗的类型、内容、确定/取消和 prompt 输入；遇到录制里没有的弹窗会打印类型和内容、截图、取消该弹窗并以非零退出。要改选择就直接改清单。
- 密码等敏感输入不会写进脚本，运行时从 `JWEAVER_INPUT_*` 环境变量读取。