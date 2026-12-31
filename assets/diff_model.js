'use strict';
// All coordinates from Git are 1-based. Line zero means the opposite side
// of an insertion or deletion. The rendered row index is always 0-based.
const basename=path=>path.slice(path.lastIndexOf('/')+1);
const directory=path=>path.slice(0,Math.max(0,path.lastIndexOf('/')));
function testPath(path){
  const parts=path.split('/'),file=parts.pop();
  return parts.some(p=>/^(?:__tests__|(?:.*[._-])?(?:unit[._-]?)?tests?)$/i.test(p))||
    /(?:^test_|_test\.|[.-](?:test|spec)s?\.)/i.test(file)||
    /(?:Tests?|Specs?)\.(?:cs|vb|java|kt)$/.test(file);
}

// An in-place save replaces a subset of the exact previous inventory.
// Resolve every reference before changing the first file or its totals.
function fileUpdates(snapshot,prior,inventory){
  if(!prior)throw Error('Missing inventory');
  const seen=new Set(),changes=[];
  for(const update of snapshot.diff){
    const slot=inventory.get(update.path);
    if(!slot||seen.has(update.path))throw Error('Invalid file update');
    seen.add(update.path);
    const old=prior.diff[slot.index],file=mergeFile(update,old);
    if(file!==old)changes.push({slot,old,file});
  }
  return changes;
}

function mergeDiff(snapshot,prior){
  // Saves normally keep Git's path order. Only build a lookup if a path
  // moved, appeared or disappeared between snapshots.
  let files;
  const diff=snapshot.diff.map((file,index)=>{
    if(!file.reuse&&!file.reuseBase)return file;
    let old=prior?.diff[index];
    if(old?.path!==file.path){
      files??=new Map((prior?.diff||[]).map(f=>[f.path,f]));
      old=files.get(file.path);
    }
    return mergeFile(file,old);
  });
  return {...snapshot,diff};
}

function mergeFile(file,old){
  if(file.reuse){
    if(!old||old.version!==file.version)throw Error('Missing file version');
    return old;
  }
  if(file.reuseBase){
    // The suffix is the change digest. Git object IDs may have 40 or 64 digits.
    if(!old?.base||old.version.slice(0,-64)!==file.version.slice(0,-64))throw Error('Missing base');
    file.base=old.base;
  }
  return file;
}

// Score similar lines inside a single replacement. Bounded, monotone alignment
// avoids pairing every line with its neighbour when a new statement is inserted.
function features(line){
  const value=line.trim();
  const words=new Set(value.match(/[\p{L}\p{N}_$]+/gu));
  return {value,words};
}
function likeness(a,b){
  if(a.value===b.value)return a.value?1:.15;
  const total=a.words.size+b.words.size;
  if(!total||!a.value||!b.value)return 0;
  let common=0;
  for(const token of a.words)if(b.words.has(token))common++;
  const similarity=2*common/total;
  return similarity>=.32?similarity:0;
}
function align(old,newer,budget){
  const m=old.length,n=newer.length;
  const pairs=[];
  function pad(a,b,endA,endB){
    while(a<endA||b<endB)pairs.push([a<endA?a++:-1,b<endB?b++:-1]);
  }
  if(!m||!n||m*n===1||m*n>Math.min(6400,budget.left)||
     old.some(l=>l.length>1200)||newer.some(l=>l.length>1200)){
    pad(0,0,m,n);
    return pairs;
  }
  budget.left-=m*n;
  const a=old.map(features),b=newer.map(features);
  const width=n+1,score=new Float32Array((m+1)*width),take=new Uint8Array(m*width);
  for(let i=m-1;i>=0;i--)for(let j=n-1;j>=0;j--){
    const k=i*width+j,weight=likeness(a[i],b[j]);
    const skip=Math.max(score[k+width],score[k+1]);
    // Compare at the stored precision so ties pair the earliest lines.
    const match=Math.fround(weight+score[k+width+1]);
    if(weight>0&&match>=skip){take[k]=1;score[k]=match}
    else score[k]=skip;
  }
  let i=0,j=0,x=0,y=0;
  while(i<m&&j<n){
    const k=i*width+j;
    if(take[k]){
      pad(x,y,i,j);
      pairs.push([i++,j++]);
      x=i;y=j;
    }else if(score[k+width]>score[k+1])i++;
    else j++;
  }
  pad(x,y,m,n);
  return pairs;
}

function prepareDocument(file){
  if(file.note)return {file,note:file.note,sections:[],lines:[[],[]]};
  if(file.lines)return {file,sections:[],lines:[file.lines,file.lines]};
  const old=file.base||[],after=[],sections=[];
  const budget={left:36000};
  let cursor=0;
  for(const [a,b,removed,added] of file.edits){
    const count=typeof removed==='number'?removed:removed.length;
    if(Array.isArray(removed)&&removed.length){
      if(old.length!==a-1)throw Error('Invalid deletion');
      for(const line of removed)old.push(line);
    }
    if(a-1<cursor||a-1+count>old.length)throw Error('Invalid base line');
    while(cursor<a-1)after.push(old[cursor++]);
    if(after.length!==b-1)throw Error('Invalid new line');
    const deleted=old.slice(cursor,cursor+count);
    const pairs=count&&added.length?align(deleted,added,budget):null;
    sections.push({a,b,minus:count,plus:added.length,pairs});
    for(const line of added)after.push(line);
    cursor+=count;
  }
  while(cursor<old.length)after.push(old[cursor++]);
  if(!sections.length)return {file,note:'Empty file or mode change',sections,lines:[old,after]};
  const mates=[new Uint32Array(old.length+1),new Uint32Array(after.length+1)];
  for(const h of sections)if(h.pairs)for(const [left,right] of h.pairs){
    if(left<0||right<0)continue;
    mates[0][h.a+left]=h.b+right;
    mates[1][h.b+right]=h.a+left;
  }
  const crlf=file.crlf?.map(numbers=>new Set(numbers));
  return {file,sections,lines:[old,after],mates,crlf,words:new Map()};
}

function layoutDocument(doc,split){
  const [old,after]=doc.lines;
  const capacity=old.length+after.length;
  const numbers=[new Uint32Array(capacity),new Uint32Array(capacity)];
  const offsets=[new Uint32Array(old.length+1),new Uint32Array(after.length+1)];
  const changed=new Uint8Array(capacity),sections=[];
  let pos=0,a=1,b=1;
  function emit(x,y,edit){
    if(x){numbers[0][pos]=x;offsets[0][x]=pos}
    if(y){numbers[1][pos]=y;offsets[1][y]=pos}
    if(edit)changed[pos]=1;
    pos++;
  }
  for(const block of doc.sections){
    while(a<block.a)emit(a++,b++,false);
    const start=pos;
    if(split&&block.pairs){
      for(const [x,y] of block.pairs)emit(x<0?0:a+x,y<0?0:b+y,true);
    }else{
      // One continuous deletion followed by the addition, in Git order.
      for(let i=0;i<block.minus;i++)emit(a+i,0,true);
      for(let j=0;j<block.plus;j++)emit(0,b+j,true);
    }
    sections.push({start,end:pos-1,...block});
    a+=block.minus;
    b+=block.plus;
  }
  while(a<=old.length)emit(a++,b++,false);
  return {split,sections,numbers,offsets,changed,length:pos};
}

function upperBound(values,number){
  let lo=0,hi=values.length;
  while(lo<hi){
    const mid=(lo+hi)>>>1;
    if(values[mid]<=number)lo=mid+1;
    else hi=mid;
  }
  return lo;
}

// Token matching is independent of the language highlighter. Preserve whitespace
// differences and refine one-token replacements to the changed characters.
function wordChanges(a,b,structured){
  const result=[[],[]];
  if(!a||!b||a===b)return result;
  let i=0,j=0,oldAt=0,newAt=0;
  // A minified file can be one long line. Trim common ends in linear
  // time whenever the quadratic token comparison would exceed its budget.
  function changedMiddle(){
    if(structured)delta(a.length,b.length);
    return result;
  }
  if(a.length+b.length>6000)return changedMiddle();
  const tokens=s=>Array.from(s.matchAll(/[\p{L}\p{N}_$]+|\s+|=>|==|!=|>=|<=|&&|\|\||\?\?|\S/gu));
  const x=tokens(a),y=tokens(b),m=x.length,n=y.length;
  if(!m||!n||m*n>36000)return changedMiddle();
  const width=n+1,score=new Uint16Array((m+1)*width);
  for(let i=m-1;i>=0;i--)for(let j=n-1;j>=0;j--){
    const k=i*width+j;
    const weight=x[i][0]===y[j][0]?(x[i][0].trim()?Math.min(16,x[i][0].length)+2:1):0;
    score[k]=Math.max(score[k+width],score[k+1],score[k+width+1]+weight);
  }
  function delta(oldEnd,newEnd){
    let left=oldAt,right=newAt;
    const limit=Math.min(oldEnd-left,newEnd-right);
    let prefix=0,suffix=0;
    while(prefix<limit&&a[left+prefix]===b[right+prefix])prefix++;
    while(prefix+suffix<limit&&a[oldEnd-1-suffix]===b[newEnd-1-suffix])suffix++;
    if(prefix>=3||suffix>=3||prefix+suffix===limit){
      // Never split a UTF-16 surrogate pair at a highlight boundary.
      if(/[\uD800-\uDBFF]/.test(a[left+prefix-1]||''))prefix--;
      if(/[\uDC00-\uDFFF]/.test(a[oldEnd-suffix]||''))suffix--;
      left+=prefix;right+=prefix;oldEnd-=suffix;newEnd-=suffix;
    }
    if(left<oldEnd)result[0].push([left,oldEnd]);
    if(right<newEnd)result[1].push([right,newEnd]);
  }
  while(i<m&&j<n){
    const k=i*width+j;
    if(x[i][0]===y[j][0]){
      delta(x[i].index,y[j].index);
      oldAt=x[i].index+x[i][0].length;
      newAt=y[j].index+y[j][0].length;
      i++;j++;
    }else if(score[k+width]>=score[k+1])i++;
    else j++;
  }
  delta(a.length,b.length);
  return result;
}
function wordRanges(doc,side,line){
  const other=doc.mates[side][line];
  if(!other)return [];
  const left=side?other:line,right=side?line:other;
  if(!doc.words.has(left)){
    if(doc.words.size>=1000)doc.words.clear();
    doc.words.set(left,wordChanges(doc.lines[0][left-1],doc.lines[1][right-1],!!doc.tokens));
  }
  return doc.words.get(left)[side];
}
