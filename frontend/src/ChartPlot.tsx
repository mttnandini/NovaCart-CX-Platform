import { Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import type { Point } from './api'

export default function ChartPlot({ data, line }: { data: Point[]; line?: boolean }) {
  const axes = <><CartesianGrid vertical={false} stroke="#eee"/><XAxis dataKey="name" fontSize={12} tickLine={false} minTickGap={16}/><YAxis fontSize={12} tickLine={false} allowDecimals={false} width={30}/><Tooltip/></>
  return <div className="chart"><ResponsiveContainer width="100%" height={220}>
    {line ? <LineChart data={data} margin={{ right: 18, bottom: 5 }}>{axes}<Line dataKey="count" name="Records" stroke="#18181b" strokeWidth={2} dot={data.length < 20}/></LineChart>
      : <BarChart data={data} margin={{ right: 18, bottom: 5 }}>{axes}<Bar dataKey="count" name="Records" fill="#27272a" radius={[4, 4, 0, 0]} maxBarSize={42}/></BarChart>}
  </ResponsiveContainer></div>
}
