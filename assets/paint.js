'use strict';
const reserved=new Set('abstract as async auto bool boolean break case catch char class const constructor continue decimal def default delegate do double else enum export extends false False final finally float fn for foreach from func function get if implements import in int interface internal is lambda let long module namespace new None null object operator override partial private protected public readonly record return sealed self set short static string struct switch this throw true True try type typeof undefined using var virtual void while with yield await awaitable and not or require package any keyof where params out ref async match mut pub impl trait extern use alias'.split(' '));
const syntax=/\/\/[^\n]*|\/\*.*?(?:\*\/|$)|#[^\n]*|[$@]?"(?:[^"\\]|\\.)*(?:"|$)|'(?:[^'\\]|\\.)*(?:'|$)|\x60(?:[^\x60\\]|\\.)*(?:\x60|$)|[\p{L}_$][\p{L}\p{N}_$]*|\b(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d+)?)\b|=>|==|!=|<=|>=|&&|\|\||\?\?|\s+|./gu;
const controlWords=new Set('break case catch continue else export finally for foreach from if import return switch throw try using while yield await'.split(' '));
function syntaxOf(path){
  const structured=structuredSyntax.language(path);
  if(structured)return structured;
  if(/\.(?:md|txt|rst|csv|tsv|log|patch|diff)$/i.test(path))return 'plain';
  if(/\.(?:py|pyw|rb|ps1|sh|yml|yaml|ini)$/i.test(path))return 'hash';
  if(/\.(?:s?css|less)$/i.test(path))return 'css';
  return 'code';
}
function role(token,prev,next,language){
  if(token.startsWith('//')||token.startsWith('/*')||token.startsWith('#')&&language==='hash')return 'comment';
  if(/^[$@]?['"\x60]/.test(token))return next===':'?'property':'string';
  if(/^\d/.test(token)||/^(?:true|false|null|undefined|False|True|None)$/.test(token))return 'literal';
  if(reserved.has(token))return controlWords.has(token)?'control':'keyword';
  if(!/^[\p{L}_$]/u.test(token))return '';
  if(next==='('||prev==='def'||prev==='function')return 'method';
  if(prev==='.'||next===':')return 'property';
  if(/^\p{Lu}/u.test(token))return 'type';
  return '';
}
function textMatches(value,regex,selected){
  const matches=[];
  regex.lastIndex=0;
  for(let match;(match=regex.exec(value));){
    if(matches.length<1000||match.index===selected)matches.push([match.index,regex.lastIndex]);
  }
  return matches;
}
// Decorate slices of the original text without constructing markup from file contents.
function renderCode(code,value,language,changes,regex,selected,readTokens){
  const hits=regex?textMatches(value,regex,selected):[];
  const limit=language==='json'?65536:3500;
  const plainLine=language==='plain'||language!=='sql'&&value.length>limit;
  const structured=!plainLine&&!!readTokens;
  let tokens=plainLine?[value]:structured?readTokens():value.match(syntax)||[];
  if(language==='json'&&value.length>3500&&tokens.length>2048)tokens=[{end:value.length,kind:''}];
  let at=0,c=0,h=0,prev='',container=code,lastStyle='',plain='';
  function flush(){
    if(plain){container.append(plain);plain=''}
  }
  for(let n=0;n<tokens.length;n++){
    const token=tokens[n],end=structured?token.end:at+token.length;
    const kind=plainLine?'':structured?token.kind:role(token,prev,tokens[n+1]?.trim()||tokens[n+2]?.trim(),language);
    while(at<end){
      while(changes[c]&&changes[c][1]<=at)c++;
      while(hits[h]&&hits[h][1]<=at)h++;
      const edit=changes[c],found=hits[h];
      const inside=edit&&at>=edit[0],match=found&&at>=found[0];
      const to=Math.min(end,edit?edit[inside?1:0]:end,found?found[match?1:0]:end);
      const style=match?(found[0]===selected?'hit activeHit':'hit'):inside?'delta':'';
      if(style!==lastStyle){
        flush();
        container=style?el('span',style):code;
        if(style)code.append(container);
        lastStyle=style;
      }
      const str=value.slice(at,to);
      if(!match&&kind){flush();container.append(el('span',kind,str))}
      else plain+=str;
      at=to;
    }
    if(!structured&&token.trim())prev=token;
  }
  flush();
}

// Index matches per line so repeated single characters in a generated file
// cannot create millions of result objects. A particular occurrence is resolved
// only when it becomes the active result.
function findInDocument(doc,layout,query,sensitive){
  if(!query||doc.note)return null;
  const regex=new RegExp(query.replace(/[.*+?^$()|[\]\\{}]/g,'\\$&'),sensitive?'gu':'giu');
  const rows=[],ends=[];
  let total=0;
  for(let r=0;r<layout.length;r++){
    for(let side=0;side<2;side++){
      if(!side&&!layout.changed[r])continue;
      const number=layout.numbers[side][r];
      if(!number)continue;
      const value=doc.lines[side][number-1];
      let count=0;
      regex.lastIndex=0;
      while(regex.exec(value))count++;
      if(count){
        total+=count;
        rows.push(2*r+side);
        ends.push(total);
      }
    }
  }
  function occurrence(n){
    const index=upperBound(ends,n),row=rows[index]>>1,side=rows[index]&1;
    const value=doc.lines[side][layout.numbers[side][row]-1];
    let match;
    regex.lastIndex=0;
    for(let k=ends[index-1]||0;k<=n;k++)match=regex.exec(value);
    return {row,side,start:match.index,n};
  }
  function from(row){
    return ends[upperBound(rows,2*row-1)-1]||0;
  }
  return {regex,rows,total,occurrence,from};
}
