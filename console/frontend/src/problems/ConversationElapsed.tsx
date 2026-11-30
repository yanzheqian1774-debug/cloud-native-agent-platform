import {useEffect,useState} from 'react';
import type {ModelProgress} from '../api/modelStream';
export function ConversationElapsed({progress,catalogue=false,main=false,dialogue=false}:{progress?:ModelProgress|null;catalogue?:boolean;main?:boolean;dialogue?:boolean}){
 const [started]=useState(()=>Date.now()),[seconds,setSeconds]=useState(0);
 useEffect(()=>{const timer=setInterval(()=>setSeconds(Math.floor((Date.now()-started)/1000)),1000);return()=>clearInterval(timer)},[started]);
 if(dialogue)return <div className="conversation-reply-wait"><p role="status">正在回复…</p><details><summary>查看响应状态</summary><p>本页本阶段已等待 {seconds} 秒。</p>{progress?.stage&&<p>传输阶段：{({PREPARE:'准备请求',CONNECT:'建立连接',SEND_REQUEST:'提交请求',WAIT_HEADERS:'等待服务响应',READ_BODY:'读取响应'} as Record<string,string>)[progress.stage]??'等待可核实的进展'}</p>}{Number.isSafeInteger(progress?.characters)&&progress!.characters!>=0&&<p>已接收 {progress!.characters} 个输出字符。</p>}<p>这些信息不代表已形成最终答复或开始业务执行。</p></details></div>;
 if(!catalogue||!progress)return <p className="f3-elapsed" role="status">请求已受理 · 本页本阶段已等待 {seconds} 秒。进展返回后自动更新，无需重复发送。</p>;
 const characters=Number.isSafeInteger(progress.characters)&&progress.characters!>=0?progress.characters!:0;
 const stages:Record<string,string>={PREPARE:'正在准备请求',CONNECT:'正在建立连接',SEND_REQUEST:'正在提交请求',WAIT_HEADERS:'正在等待服务响应',READ_BODY:'正在等待首段内容'};
 const label=characters>0?'正在生成分析建议':(stages[progress.stage??'']??(progress.kind==='stream'?'已收到响应，等待首段内容':'请求已受理，等待进展'));
 const received=characters>0?`已接收 ${characters} 个输出字符。`:'';
 if(!main)return <p className="f3-elapsed" role="status">{label}。{received}本页本阶段已等待 {seconds} 秒。</p>;
 return <><strong>{label}</strong><p role="status">{received}本页本阶段已等待 {seconds} 秒。进展返回后自动更新，无需重复发送。</p><details><summary>查看传输信息</summary><p>已接收 {characters} 个输出字符。</p>{progress.stage&&stages[progress.stage]&&<p>最近传输阶段：{stages[progress.stage]}</p>}</details><small>生成内容尚未完成核验；当前未据此开始执行或形成最终结论。</small></>;
}
