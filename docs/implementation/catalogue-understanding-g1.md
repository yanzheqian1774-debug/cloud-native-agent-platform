# G1：首次同调用候选输入后继（默认关闭）

授权目标：首个原理解调用可见可信、有界、用途准入的候选元数据，并返回准确token建议；不增加模型调用、不自动采用/执行。基准immutable111 tree db7670faaeb1982cd35630686d98229fc6a820a2，只有本隔离archive副本可改。AGENTS及G1/DoD/decision/current实现/产品与架构边界已读；不改public CRD、冻结public API、数据库、身份/执行生命周期，无新依赖/持久设施。G1内部adapter/input版本后继，旧v3/v4及decoder保持字节。真实注册/治理启用、自然chat UI接线和真实模型双场景留后续，不假HUMAN_REVIEWED。

方案：
- 新内部candidate frame版本、明确purpose策略和reader端口。以现ConversationSourceAccess.execute及sources验证发布/当前READ/四合成schema；白名单metadata，不发正文/秘密/伪角色/推荐理由。actor/domain/conversation/message/当前journal和tuple/contentDigest绑定frame/token。数量/字节截断、权限/失败/未知显式区分，目录来源慢/失败返回空frame继续普通理解；沿原pool上界并设局部statement_timeout，不增线程/缓存/授权架构。
- 独立v5 catalogue adapter版本/输出wire，继承原v4理解domain规则；原单次Responses transport/timeout隔离/预算保持。新请求schema约束候选token/frameDigest；解码只用原prepared payload，验证精确schema，旧v4结果走原decoder。建议是只读proposal，不变成用户声明/执行权；返回时以当前owner READ及原准确tuple重核。撤权返回建议不可用而不丢普通答复，不刷新目录替换建议。
- 显式install/app.state端口：必须收到真实已注册精确新profile及启用的用途policy，缺配置保持原路由。仅初理解，旧routing/已工作/失败重试不接入。原API内部选择新service并bind frame，GET/read用准确profile识别。已有同key invocation只读原结果，不重新build或dispatch（REQUESTED/AUTH_PENDING的后继恢复另列缺口，不重放UNKNOWN）。
- 复用新版本credential wrapper/Responses worker选择和原完整request计量，旧transport/policy不改。纯mock provider exchange验证只有一次同请求，无实际HTTP/模型。部署bootstrap仅显式端口，不假已注册或随环境自动启。

影响：新增frame/reader、wire/transport/opt-in组成模块；仅API和worker增加精确v5端口选择。旧profile/原v4策略和输出schema不变，未配置分支原行为。0migration/0新表/0权限/0额度变更。

验证：有区分力纯测试（真实sources代码加受控owner边界，不用DB）覆盖用途/身份/原message、exact发布/READ/撤权/错摘要、有限投影/截断/未知/注入数据、schema/token跨frame、原prepared解码/旧decoder、单次exchange与全payload预算、默认关闭/旧key不dispatch。只定向pytest/ruff，不full/真实PG/API/provider。补丁相对immutable111净导出，源hash/旧保护文件byte验证。

风险与边界：真实注册模型/approval/allowance/config以及BFF安装需原owner；无真实注册不启用。source slow端到端受既有pool等待上界，局部statement_timeout不宣称完全实时目录。新profile READ/历史服务选择须明确保留；无目录可用不代表无资料。材料/规范角色未真实声明则不输出。不会替代自然采购/交接真实闭环及实际UI验收。

## 后续同范围授权落实

ROOT明确要求补未dispatch恢复，复用原invocation.conversation_context的显式catalogue-invocation-provenance.v1非正文codec；旧v3/v4默认不变。精确tuple/token/purpose/frame摘要在原typed repository.claim先落盘，原JSON codec回读；AUTH_PENDING/REQUESTED按原准确发布元数据重建同frame并重验READ/用途，不再目录发现。恢复字段/摘要不全时可恢复拒绝，不擅发新调用；已dispatch/UNKNOWN只读。没有SQL/表/新持久层。

目录调用补显式SQL身份数量上限（maxCandidates+1）、单条statement_timeout及扫描monotonic deadline，原sources默认无这些新参数行为保持。声明部分/不完整范围，超时未知不当无资料。原pool等待仍原上限，不能称硬端到端250ms。候选复核放v5 service的_record_observation、原dispatch_guard退出后，不在I/O保护区内嵌套新owner连接。新service/transport/typed repo wrapper/显式installer port共同组成候选，不能只接dataclass宣称已启。

## 派生读/现有读取投影的同范围补正

全部实际送模来源（不只proposal）作为v5派生内容依赖，原invocation provenance的集合摘要绑定原prepared帧；原DRAFT source reader动态选v5，原PrivateConversations mask保原结果/事实但拒展示。私有记录只用精确已授权DRAFT receipt落原owner事实，不改公有source READ。历史按原准确tuple+当前READ，不重验生成期purpose/预算；新请求/未dispatch恢复仍严格重验。v5 preview在原Responses callback→job处去正文、保计数；隔离监督不能关闭。原GET invocation仅v5加元数据投影，缺失/未读/非终态诚实返回；不新公有endpoint、不授采用权。52项新纯/进程内组合是有限代码证据，非真实provider/PG/普通账号自然全链。
