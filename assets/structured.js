'use strict';

// These scanners style the original characters. Incomplete edits and duplicate
// keys must stay readable, and no formatter can change the diff coordinates.
const sourceSyntax=(()=>{
  const lineLimit=3500,jsonLimit=65536,rangeLimit=2048;
  const jsonMarkers=/["']|\/[/*]/g,tomlMarkers=/["'#\[\]]/g;
  const bare=/[A-Za-z0-9_$-]+/y;
  const stamp=/(?:\d{4}-\d{2}-\d{2}(?:[Tt ](?=\d{2}:)|\b))?(?:\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})?)/y;
  const number=/[+-]?(?:0x[\da-fA-F_]+|0o[0-7_]+|0b[01_]+|(?:\d[\d_]*(?:\.[\d_]*)?|\.\d[\d_]*)(?:[eE][+-]?[\d_]+)?|inf|nan|Infinity|NaN)\b/y;
  function language(path){
    if(/\.(?:sql|tsql|psql|pgsql|plsql|mysql|mssql|sqlcmd|ddl|dml|pks|pkb|hql)$/i.test(path))return 'sql';
    if(/\.(?:json|jsonc|json5|jsonl|ndjson|geojson|webmanifest)$/i.test(path))return 'json';
    if(/\.toml$/i.test(path))return 'toml';
    if(/\.(?:md|txt|rst|csv|tsv|log|patch|diff)$/i.test(path))return 'plain';
    return codeSyntax.language(path);
  }
  function keyAt(value,end,toml){
    while(end<value.length&&/\s/.test(value[end]))end++;
    if(!toml)return value[end]===':';
    if(value[end]==='.')return !/\d/.test(value[end-1])||!/\d/.test(value[end+1]);
    return value[end]==='=';
  }
  function config(value,state,tokens,toml){
    if(!tokens&&!state){
      if(!toml&&!value.includes('/*')&&!value.endsWith('\\'))return null;
      if(toml&&!/[\[\]]|"""|'''/.test(value))return null;
    }
    const markers=tokens&&!tokens.compact?null:toml?tomlMarkers:jsonMarkers;
    let depth=state?.depth||0,quote=state?.quote||'',i=0,start=0;
    const header=toml&&!depth&&!quote&&/^\s*\[/.test(value);
    function emit(end,kind=''){
      if(tokens&&end>start)tokens.add(end,kind);
      i=start=end;
    }
    function nameKind(end,fallback){
      if(header)return 'type';
      return keyAt(value,end,toml)?'property':fallback;
    }
    while(i<value.length){
      if(markers&&!quote){
        markers.lastIndex=i;
        emit(markers.exec(value)?.index??value.length);
      }
      if(i===value.length)break;
      if(quote==='*/'||!quote&&!toml&&value.startsWith('/*',i)){
        const end=value.indexOf('*/',quote?i:i+2);
        quote=end<0?'*/':'';
        emit(end<0?value.length:end+2,'comment');
        continue;
      }
      const ch=value[i];
      if(!quote&&(toml?ch==='#':value.startsWith('//',i))){
        emit(value.length,'comment');
        break;
      }
      if(quote||ch==='"'||ch==="'"){
        if(!quote){
          quote=toml&&value.startsWith(ch.repeat(3),i)?ch.repeat(3):ch;
          i+=quote.length;
        }
        const escaped=!toml||quote[0]==='"';
        let continued=false;
        while(i<value.length){
          if(escaped&&value[i]==='\\'){
            continued=i+1===value.length;
            i=Math.min(i+2,value.length);
            continue;
          }
          if(!value.startsWith(quote,i)){i++;continue}
          i+=quote.length;
          if(quote.length===3){
            // One or two extra quote marks belong to the multiline value.
            for(let n=0;n<2&&value[i]===quote[0];n++)i++;
          }
          quote='';
          break;
        }
        if(quote.length===1&&!(continued&&!toml))quote='';
        emit(i,quote?'string':nameKind(i,'string'));
        continue;
      }
      if(toml&&ch==='[')depth++;
      if(toml&&ch===']')depth=Math.max(0,depth-1);
      if(markers){emit(i+1);continue}
      bare.lastIndex=i;
      const word=bare.exec(value);
      if(word&&(header||keyAt(value,bare.lastIndex,toml))){
        emit(bare.lastIndex,header?'type':'property');
        continue;
      }
      stamp.lastIndex=number.lastIndex=i;
      if(toml&&stamp.test(value)){emit(stamp.lastIndex,'literal');continue}
      if(toml&&word&&/^\d{4}-\d{2}-\d{2}$/.test(word[0])){emit(bare.lastIndex,'literal');continue}
      if(number.test(value)){emit(number.lastIndex,'literal');continue}
      if(word){
        emit(bare.lastIndex,/^(?:true|false|null)$/.test(word[0])?'literal':'');
        continue;
      }
      emit(i+(value.codePointAt(i)>0xffff?2:1));
    }
    return depth||quote?{depth,quote}:null;
  }
  function scanner(language){
    if(language==='sql')return sqlSyntax.scan;
    if(language==='json'||language==='toml')return (value,state,tokens)=>config(value,state,tokens,language==='toml');
    return (value,state,tokens)=>codeSyntax.scan(language,value,state,tokens);
  }
  function reader(language,lines,initial=null){
    const scan=scanner(language);
    // Each pane has independent multiline state. Allocate token ranges
    // only for visible rows, even when jumping to the middle of a file.
    const states=[initial];
    function stateAt(index){
      while(states.length<=index){
        const n=states.length-1;
        states.push(scan(lines[n],states[n],null));
      }
      return states[index];
    }
    function read(index,commentsOnly=false){
      const value=lines[index],tokens=[];
      // Wide generated rows can have thousands of tiny tokens. Keep their
      // comment spans and continue tracking the state beyond the display cap.
      const wide=value.length>lineLimit;
      const compact=commentsOnly||value.length>(language==='json'?jsonLimit:lineLimit);
      function add(end,kind=''){
        const prior=tokens.at(-1);
        if(!end||end===prior?.end)return;
        const sparse=compact||wide&&tokens.length>=rangeLimit;
        if(sparse&&kind!=='comment'||tokens.length>=rangeLimit*2)kind='';
        if(!kind&&prior?.kind==='')prior.end=end;
        else tokens.push({end,kind});
      }
      const next=scan(value,stateAt(index),{add,compact});
      add(value.length);
      if(states.length===index+1)states.push(next);
      return tokens;
    }
    read.end=()=>stateAt(lines.length);
    return read;
  }
  return {language,reader,scanner};
})();
