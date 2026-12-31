'use strict';

function textMatches(value,regex,selected){
  const matches=[];
  regex.lastIndex=0;
  for(let match;(match=regex.exec(value));){
    if(matches.length<1000||match.index===selected)matches.push([match.index,regex.lastIndex]);
  }
  return matches;
}
// Decorate slices of the original text without constructing markup from file contents.
function renderCode(code,value,tokens,changes,regex,selected){
  const hits=regex?textMatches(value,regex,selected):[];
  let at=0,c=0,h=0,container=code,lastStyle='',plain='';
  function flush(){
    if(plain){container.append(plain);plain=''}
  }
  for(const {end,kind} of tokens??[{end:value.length,kind:''}]){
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
