import { Icon } from './icons'

const ideas = [
  ['building','公司研究','分析这家公司的业务结构、竞争优势和主要风险，并列出判断依据。研究标的：'],
  ['layers','行业分析','梳理行业供需变化、竞争格局和未来一年的关键变量。研究行业：'],
  ['chart','财报解读','对比最近两期财报，解释营收、利润和经营现金流的主要变动。研究标的：'],
  ['pie','估值分析','选取可比公司，对比估值倍数并说明关键假设和敏感性。研究标的：'],
  ['globe','宏观研究','分析近一年利率、通胀和信贷数据的变化及其影响，注明数据来源。研究地区：'],
]

export function PromptIdeas({onPick}:{onPick:(text:string)=>void}) {
  return <div className="ideas" role="group" aria-label="研究问题模板">
    {ideas.map(([icon,label,text])=><button type="button" key={label} onClick={()=>onPick(text)} title={text}>
      <Icon name={icon}/>{label}
    </button>)}
  </div>
}
