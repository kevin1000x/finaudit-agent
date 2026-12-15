# 离线知识层验证记录

2026-12-11 在 Python 3.12.14 上执行。从仓库根目录运行 `python -m pip install -e ".[dev]"`。
核查页仍按原来的五态规则判定数值，以下离线工具不参与线上作答。

## 条文定位 AC-07

| 官方正文 | 范围 | 规范化快照 | 本次抽中的条号 |
|---|---:|---|---|
| [企业会计准则第 14 号，2017 年版](https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/201709/t20170907_2694006.htm) | 45 条 | [收入](../../../src/knowledge/sources/cas14.txt) | 31、10、7、19、26、41、27、9、42、14、28、39、22 |
| [企业会计准则第 28 号，2006 年版](https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/200806/t20080618_46220.htm) | 18 条 | [会计政策、会计估计变更和差错更正](../../../src/knowledge/sources/cas28.txt) | 15、2、8、6、18、3、17 |

从官方 HTML 中提取第一章至附件下载之前的正文段落，解码实体、去空白，每个非空段落占一行，UTF-8、LF。
本地读取时校验正文 SHA-256、条号连续性和非空正文。引用中的 `source_sha256` 对应正文快照。
用 `random.Random(20261211).sample` 在 63 条中不放回抽取 20 条，通过按号查询取得引用。
独立的 HTML 解析器在原网页查找同名文件和唯一的段首条号，去空白后核对至下一条或章的全文。
**20/20 可定位**，达到 18/20 门槛。此数只衡量这两份准则的引文能否查回，不测自由问答相关性或外部审计认可度。

```sh
python -m knowledge article 14 43
python -m knowledge search 追溯调整法 --standard 28
curl -fLsS https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/201709/t20170907_2694006.htm -o /tmp/cas14.htm
curl -fLsS https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/200806/t20080618_46220.htm -o /tmp/cas28.htm
python -m eval.citations /tmp/cas14.htm /tmp/cas28.htm
```

本次原始网页 SHA-256 如下。网页模板可变，因此评测输出同时保留每条定位结果。

- 第 14 号 `a6e7af69e6e26d3702f5fdd76b336f3aed8c60833a0c7fc9cb789630a6dc1d18`
- 第 28 号 `b89c340801cc6c0fd90d3eba2cc70902d88c71cf2d197733fe8c26ab790df872`

## 跨期说明 C4

```sh
python -m knowledge basis 扣非净利润
python -m knowledge basis 研发费用
python -m knowledge basis 新收入准则
python -m eval.c4
```

本轮 **3/3 通过**。说明是按主题编写的有限材料，检索只使用问题和指标库。
判分先校验冻结清单，再核对指标、版本、文件集合、引用记录摘要、执行哈希和必要措辞。
这些检查可发现已知回归，不能判断任意新表述的含义。引文摘要在核过下列原文后固定，换版须复查。
当前 C4 题面公开，分数不代表未见问题的准确率。

- [证监会 2008 年公告](https://www.csrc.gov.cn/csrc/c101802/c1004905/content.shtml)二（三）与
  [2023 年公告](https://www.csrc.gov.cn/csrc/c101954/c7451398/content.shtml)附件 1 三（二）、三（十五）、十。
  留意政府补助例外、股份支付项目和可比期影响披露。
- [财会〔2018〕15 号附件 1](https://www.mof.gov.cn/gkml/caizhengwengao/wg2018/wg201806/201809/P020180910567409523056.pdf)
  第 4–5 页，区分管理费用科目和报表单列的研发费用。
- 收入准则第四十三条明确可比期间信息不予调整。第 28 号第六条是补充依据，
  指标库原登记的第十一至十六条未动。政策变更与前期差错更正不能混用。

## 年报与路径实验

[MD&A 复核](MDA.md)在两份已验年报中抽出 150 段，均能查回相应 PDF 页。未测漏段率。
[C5 对照](H3.md)发现原题的交易方向不构成所述闭环，另设反向正对照。
指定政策后，逐项扫描与路径遍历均找出 7 个直接依赖。没有证明图谱必要性，按 D-007 跳过。
两项研究均未改变 `eval.run` 对生产问答路径的计分分母。
