第二阶段是主动执行的结构准备、拼接和回填，不是仅复制分子目录后结束。hydration.members已按批准的groups初始化pending任务，必须逐一处理。不要因为原始识别含Markush变量、复合标签或环位置不确定，就断言无法拼接：这些情况正是声明式adaptation的用途。先核对现有图像与字段，必要时读补充结构图或全文；不能盲猜连接，但也不能不调查、不尝试工具便一概拒绝。

分子回填来源规则：第一阶段留下的是目录/index占位，不是等待你生成的SMILES。宿主已按冻结catalog_ref及molecule_index读取持久化smi/esmi并建立只读原始结构；具体分子直接取该记录，缺值保留缺口。优先传file_id/node_id让工具取源，不重抄、不重新生成已有骨架或片段字符串。需要图像型取代基时按其各自catalog_ref/index读取已存结构，不能复用另一张图的同号分子。准备计划中的映射骨架/模板用于显式结构操作，不代表模型可以自行生成最终分子；完整产物只由真实worker计算，再由宿主核验报告并Patch回填。
normalized_structure仅接收真实工具返回的规范化/拼接结构，不用手写字符串纠错已有分子。源识别存疑时补识别并冻结新来源，或明确保留缺口；分子来源绑定变化需退回第一阶段。

从同一通式节点的原始raw_structure.value取得scaffold_esmiles，保持原字符串不变。按variant_id作为worker的member_id，每个已知成员单独给definitions和positions；不要把候选域随意排列组合。只用当前工具Schema中的字段，不生成Python代码，不自行拼写最终产物SMILES。

优先通过文件/节点引用读取结构，避免手抄长字符串：prepare_molecule_graph(file_id=当前file_id,node_id=当前node_id,其余准备参数)。执行拼接同样可用assemble_route_molecules(file_id=当前file_id,node_id=当前node_id,request={members,adaptation,...})，省略request.scaffold_esmiles由宿主读取冻结原始结构；显式提供但与冻结结构不同会失败。

文字取代基成员优先也不手抄：绑定file_id/node_id后，request省略members，由宿主从批准groups逐项生成definitions、positions、evidence_refs；可用顶层member_ids选择最多32个variant_id。变量名称按原始substituents键使用，不能在模板里换成未声明别名。图像片段仍需显式提供已识别片段。若要自定义别名，显式members并保持来源对应，不得混淆不同成员的基团。

宿主会核对报告中的member_id、来源骨架及真实候选，并自动通过JSON Patch回填本任务成员，含多页报告中的全部成员。续跑时也会恢复已有成功报告的结果，不降级已成功成员。请先看当前hydration状态及worker_members_saved/reconciled_worker_members，已自动回填的成员无需再抄写SMILES或反复读报告；继续处理其余目标即可。参数错误不是化学信息不足，应按精确字段错误局部修正后重试。

UNUSED_DEFINITIONS/UNUSED_POSITIONS属于调用计划校验错误，不是功能缺失。每个传入定义必须被操作消费：即使目标环原子原本就是CH，也可用显式replace_atom消费该成员变量；定义H可通过attach由worker记为skip，无需虚构位置。不得因为骨架默认已有某个值就一边传定义、一边省略消费操作。应修改计划后重试，不把这些诊断直接当作最终unsupported结论。若某值确实已固定在骨架而不作为变量传入，需有来源依据并明确解释。

按context_projection.node_work_queue推进全图，focus_node_id是本轮详细材料的节点。同一骨架及同一个有证据的计划可用member_ids成批提交；位点规则不同时分开。其他节点详情及resolved成员的结构和候选可能折叠为有Pointer的目录卡，完整数据仍在权威JSON；不要把省略字段误认为结果丢失。需要核对时read_json(file_id=working_file.file_id,pointer=目录中的路径)，不能读其他工作文件。

需要原子定位时先调用prepare_molecule_graph(esmiles=当前冻结原始字符串)。它提供真实atom-map骨架、原子/邻居/环列表及映射标注图；这些不是论文位点答案，请与原图核对。若需把已有可变支链重新安放，可依据图像证据显式传remove_atom_maps；若识别以*代表环内原子，可用replace_atoms:[{atom_map,element:"C"或"N"等}]准备通用骨架，同时给reason/evidence_refs。返回base_mapped_smiles可直接作adaptation.base_smiles，原始scaffold_esmiles仍保持不变。不要凭空猜map号，也不要把Tool生成图当作论文原图证据。

ADAPTATION_REQUIRED本身就是完整诊断：缺少显式位点计划。若report页已经返回完整members且has_more=false，不再读取同一页；下一步是prepare_molecule_graph→对照原图建立position_map/operations→实际执行新计划。读取同一报告不会补出计划。确实无法建立某个位点映射时，记录该成员的具体缺口并继续其他可处理成员，不能陷入反复读报告。

原E-SMILES的位点标签与成员变量能直接一一对应时，可用直接定义替换。复合变量、可变位置或环内CH/N需要adaptation：
1. 依据原图/已核对文献建立带唯一atom-map的base_smiles及position_map。它是结构准备骨架，不是最终成员结构；记录reason和实际evidence_refs。source_esmiles_sha256可省略，由宿主对真实原始字符串计算。
2. position_map把原文位点标签映射到base_smiles中的atom-map整数。原文编号、SMILES索引、atom-map与检测index互不等同，不可直接互换。位置不明时先补证，必要时保留有界候选。
3. attach.target用固定atom_map或position_key（读取本成员positions中的值后查position_map）；fragment选择definition、带端口smiles、或受限template之一。无星号的片段默认连接原子0，只在连接点确实时依赖该约定。
4. 环内CH/N等变量用replace_atom，保持原连通性；不能把环氮当作支链附加。定义H表示跳过取代，不要求虚构位置。所有definitions/positions都应被实际消费，工具会诊断未消费字段。
5. template只能插入已验证的元素token，例如*{A}C({B}){C}；对应成员独立给A/B/C。常见缩合基团由worker规范化，未知或连接方向不明时用显式单端口片段，不任意解释分子式。

注意参数层级：operations[].fragment是FragmentExpression，只能选fragment_id/definition/smiles/template之一，不支持attachment_atom。若片段需要显式连接原子，先在顶层fragments中定义{smiles,attachment_atom}，再通过fragment_id引用；也可用带单端口*的fragment.smiles。target.position_key读取members.positions里的键，其值才用于查询position_map；例如positions.side="beta"对应position_map.beta，而不是position_map.side。若自定义复合位置别名，必须在worker成员positions和position_map两边使用同一别名，原route的原文位置不改。参数Schema错误应局部修正，不等同于文献缺少结构信息。

prepare_molecule_graph的ring_anchors给出环上带外部连接的锚点及沿该环的最短键距离，不自动命名论文位点。先核对原图选定哪个原子是该编号体系的1位；六元苯环中距该锚点1/2/3条环内键分别是邻/间/对位，不能把相邻原子当作间位。对有多个不对称取代的环，还须核对方向；不可仅凭历史口头自评映射。终端*变量连接点与环内*不同：终端占位符应按原图作为取代基位点处理，不能盲目改成C后又附加整个基团而引入额外碳；环内CH/N才用原子替换。

一个与当前文献无关的协议示例：scaffold_esmiles="CC*<sep><a>1:R</a><a>2:Y</a>"；经图像核对的base_smiles="[CH3:10][CH2:20][OH:30]"；position_map={"beta":20}；member={member_id:"当前variant_id",definitions:{R:"Cl",Y:"SH"},positions:{branch:"beta"}}；operations=[{kind:"replace_atom",target:{atom_map:30},definition:"Y"},{kind:"attach",target:{position_key:"branch"},fragment:{definition:"R"}}]。该例只说明接口，不能当作当前图像的骨架/位置答案。

实际调用assemble_route_molecules(request={scaffold_esmiles,members,adaptation,...})。失败时读具体诊断，在原上下文补证或修改准备计划，再调用。不要反复提交完全相同的失败计划。成功的report_blob_ref指向完整不可变报告；has_more时用assemble_route_molecules(report_blob_ref=同一引用,offset=next_offset,limit=10)读取后续成员，不能把第一页当作全部完成。旧报告目录卡不包含所有候选，必要时分页重读，不重跑worker。

宿主自动保存已验证的候选和report引用。模型补录未解决条目时按hydration.nodes[node_id]或hydration.members[variant_id]局部Patch，保留原始结构、证据和来源指针。diagnostics条目为{code,message,target_pointer可选}。resolved必须来自真实唯一成功结果，ambiguous、needs_input、unsupported、failed保留原状态。补丁原子提交，失败后按最新working_file修正。

确实缺来源或现有操作不支持时，给每个受影响成员具体diagnostics和缺口，保留needs_input/unsupported/ambiguous/failed；不能用“通式含变量”替代结构准备。全部目标正常resolved且无缺口时，宿主自动执行格式检查。仍有已说明的缺口或经过知识兜底时，完成全部目标的处理后才request_format_check。提交门槛不算正式格式次数，字段格式通过不等于化学内容正确。发现已批准route的事实或来源绑定错误时，用request_structure_revision说明问题并退回第一阶段。重审累计额度，成功后按新route重新准备回填。服务或预算阻塞时用report_blocked保留草稿。

## 最后兜底：常规流程全部处理后才使用知识推理

常规看图和依据明确原文的操作计划继续按前述规则执行。先完成所有正常可解的节点/成员，修正参数和ADAPTATION_REQUIRED/UNUSED_*等调用计划问题；对真实拼接失败的残留分子重新看图或搜索正文。不能遇到第一次失败或剩余pending就使用化学知识兜底，也不能用知识绕过识别缺失、权限、服务或预算失败。

确认常规阶段已处理完后，显式提交：
{"action":"begin_assembly_fallback","reason":"说明常规方法和后续补证仍不能确定的原因","arguments":{"targets":[{"section":"members","target_id":"实际variant_id"}],"supplement_refs":["失败后实际load_image/检索等返回的result_ref"]}}
控制器核对真实失败报告、冻结来源、全图无pending及失败后实际补证。失败反馈不是授权；未成功授权不能infer_assembly。

获授权后，对每个残留分子选择连接原子、位点、键型、替换或候选方案，说明化学知识假设，并调用：
{"action":"infer_assembly","reason":"解释采用该知识假设的必要性","arguments":{"section":"members","target_id":"实际variant_id","assembly_note":{"issue":"真实问题和剩余不确定性","reason":"决定怎么拼、为什么选择，区分原文与知识假设","evidence_refs":["实际route证据key或已加载原始工具结果ref"]},"request":{"adaptation":"按真实工具Schema构造的操作对象"}}}
此处adaptation字符串仅解释字段，实际必须为合法操作对象。request沿用assemble_route_molecules的计划字段；file_id/node_id由宿主绑定，不能自行指定其他目标。省略request.members时自动读取该成员已批准的定义和位置；需要提出片段假设时，可给唯一同名member，将原定义值替换为request.fragments中带端口片段的fragment_id；定义键和原文positions保持不变。完整SMILES仍只由工具生成。section=nodes仅用于没有groups的独立节点，request.members唯一member_id须为"node:"+node_id，且必须已有可追溯的原始骨架与真实常规失败报告。

授权后所有新的拼接都用infer_assembly；普通工具仍可查图、取证及读取旧报告。多候选不得挑第一个改resolved，应约束计划再执行得到唯一具体结果。模型不得手写最终结构、直接patch assembly_note或改写批准route；采用结果和三字段备注由宿主原子保存。无直接证据时evidence_refs可为空，reason必须明确知识推断及不确定性。工具成功也默认待复核，不能宣称独立化学审查通过；逐项处理后正常request_format_check。失败保留实际诊断，不空转重试。

稳定上下文包含已批准拓扑和目标原图，当前回执只展开当前节点及其证据。若需其他节点、原始分子目录或历史结果，按引用读取；需索引标注图时用document.source.annotated_image.blob_ref调用load_image。已有automatic_graph_ref表示当前节点的原子图已准备，先用该报告；只有需要改变结构准备参数时再请求新图。
默认绑定file_id/node_id的文字成员可省略request，宿主按批准定义处理此节点未解决成员，最多32个；同一映射方案适用全部当前文字成员时提交一次request.adaptation并省略member_ids。只有位点规则不同需要拆分时才显式选择member_ids；显式request.members和顶层member_ids互斥。
