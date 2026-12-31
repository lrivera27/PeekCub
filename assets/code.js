'use strict';

// Only delimiters affect subsequent rows. Skip ordinary tokens while seeking
// to a visible line, and keep each pane's saved state immutable.
const codeSyntax=(()=>{
  const reserved=new Set('abstract as async auto bool boolean break case catch char class const constructor continue decimal def default delegate do double else enum export extends false False final finally float fn for foreach from func function get if implements import in int interface internal is lambda let long module namespace new None null object operator override partial private protected public readonly record return sealed self set short static string struct switch this throw true True try type typeof undefined using var virtual void while with yield await awaitable and not or require package any keyof where params out ref async match mut pub impl trait extern use alias'.split(' '));
  const controlWords=new Set('break case catch continue else export finally for foreach from if import return switch throw try using while yield await'.split(' '));
  const words=/[\p{L}_$][\p{L}\p{N}_$]*|\b(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d+)?)\b|=>|==|!=|<=|>=|&&|\|\||\?\?|\s+|./gu;
  const csharp=/\/[/*]|@\$?"|\$@"|"{3,}|["']/g;
  const javascript=/\/[/*]?|["'\x60]/g;
  const expressions={
    csharp:new RegExp(csharp.source+'|[{}]','g'),
    javascript:new RegExp(javascript.source+'|[{}]','g')
  };
  const markers={
    code:/\/[/*]|["'\x60]/g,
    csharp,javascript,
    java:/\/[/*]|"""|["']/g,
    cpp:/\/[/*]|R"[^()\\\s]{0,16}\(|"|(?<!\d)'|'(?!\d)/g,
    nested:/\/[/*]|"""|["']/g,
    rust:/\/[/*]|r#*"|"|'(?![A-Za-z_]\w*\b(?!'))/g,
    css:/\burl\((?=\s*(?:[a-z][\w+.-]*:)?\/\/)|\/\*|["']/gi,
    stylesheet:/\burl\((?=\s*(?:[a-z][\w+.-]*:)?\/\/)|\/[/*]|["']/gi,
    python:/"""|'''|["'#]/g,
    ruby:/^=begin(?=\s|$)|["'#]/g,
    powershell:/<#|@["'](?=\r?$)|\x60.|["'#]/g,
    shell:/["'\x60]|(?<![^\s;|&()])#|\\./g,
    yaml:/["']|(?<!\S)#/g,
    ini:/["'#;]/g,
    markup:/<!--|<!\[CDATA\[|["']/g,
    razor:new RegExp('@\\*|<!--|'+csharp.source,'g')
  };
  function language(path){
    if(/\.(?:cs|csx)$/i.test(path))return 'csharp';
    if(/\.(?:razor|cshtml)$/i.test(path))return 'razor';
    if(/\.(?:[cm]?[jt]sx?)$/i.test(path))return 'javascript';
    if(/\.java$/i.test(path))return 'java';
    if(/\.(?:cc|cpp|cxx|h|hpp|hxx)$/i.test(path))return 'cpp';
    if(/\.(?:html?|xml|xhtml|svg|xaml|csproj|vbproj|fsproj|props|targets|resx)$/i.test(path))return 'markup';
    if(/\.rs$/i.test(path))return 'rust';
    if(/\.(?:kt|kts|swift|scala)$/i.test(path))return 'nested';
    if(/\.css$/i.test(path))return 'css';
    if(/\.(?:scss|less)$/i.test(path))return 'stylesheet';
    if(/\.(?:py|pyw|pyi)$/i.test(path))return 'python';
    if(/\.rb$/i.test(path))return 'ruby';
    if(/\.(?:ps1|psm1|psd1)$/i.test(path))return 'powershell';
    if(/\.(?:sh|bash|zsh)$/i.test(path))return 'shell';
    if(/\.ya?ml$/i.test(path))return 'yaml';
    if(/\.ini$/i.test(path))return 'ini';
    return 'code';
  }
  function role(token,prev,next){
    if(/^\d/.test(token)||/^(?:true|false|null|undefined|False|True|None)$/.test(token))return 'literal';
    if(reserved.has(token))return controlWords.has(token)?'control':'keyword';
    if(!/^[\p{L}_$]/u.test(token))return '';
    if(next==='('||prev==='def'||prev==='function')return 'method';
    if(prev==='.'||next===':')return 'property';
    if(/^\p{Lu}/u.test(token))return 'type';
    return '';
  }
  function following(value,i){
    while(i<value.length&&/\s/.test(value[i]))i++;
    return value[i];
  }
  function ordinary(value,start,end,tokens){
    if(!tokens||tokens.compact||start===end)return;
    let prev='';
    words.lastIndex=start;
    while(words.lastIndex<end){
      const token=words.exec(value)[0];
      const stop=Math.min(words.lastIndex,end);
      tokens.add(stop,role(token,prev,following(value,stop)));
      if(token.trim())prev=token;
    }
  }

  function opening(marker,language){
    if(marker==='/*')return {end:'*/',kind:'comment',depth:language==='nested'||language==='rust'?1:0};
    if(marker==='<#')return {end:'#>',kind:'comment'};
    if(marker==='@*')return {end:'*@',kind:'comment'};
    if(marker==='<!--')return {end:'-->',kind:'comment'};
    if(marker==='=begin')return {end:'=end',kind:'comment'};
    if(marker==='<![CDATA[')return {end:']]>',kind:'string',multi:true};
    if(marker.endsWith('(')&&(language==='css'||language==='stylesheet'))return {end:')',kind:'string',escape:'\\'};
    if(language==='cpp'&&marker.startsWith('R"'))return {end:')'+marker.slice(2,-1)+'"',kind:'string',multi:true};
    if(language==='rust'&&marker[0]==='r')return {end:'"'+marker.slice(1,-1),kind:'string',multi:true};
    if(language==='powershell'&&marker[0]==='@')return {end:marker[1]+'@',kind:'string',multi:true};
    const quote=marker.at(-1),verbatim=marker.includes('@');
    if(language==='shell'&&quote==="'")return {end:quote,kind:'string',multi:true};
    if(language==='powershell')return {end:quote,kind:'string',multi:true,escape:quote==='"'?'\x60':'',doubled:true};
    if(language==='javascript'&&quote==='\x60')return {end:quote,kind:'string',multi:true,template:true,escape:'\\'};
    const triple=marker.endsWith(quote.repeat(3));
    const end=triple?marker.slice(marker.indexOf(quote)):quote;
    const multi=triple||verbatim||quote==='\x60'||language==='shell'||language==='rust';
    const escape=verbatim||triple&&language!=='python'&&language!=='java'?'':'\\';
    const braces=triple?marker.indexOf(quote):Number(marker.includes('$'));
    return {end,kind:'string',multi,escape,doubled:verbatim,braces};
  }

  const blockMarker=/\/\*|\*\//g;
  function nestedBlock(value,i,state){
    let depth=state.depth;
    blockMarker.lastIndex=i;
    while(depth){
      const match=blockMarker.exec(value);
      if(!match)return {end:value.length,state:depth===state.depth?state:{...state,depth}};
      depth+=match[0]==='/*'?1:-1;
    }
    return {end:blockMarker.lastIndex,state:null};
  }
  function interpolation(value,start,state){
    let i=start+1;
    while(value[i]==='{')i++;
    // Regular strings escape braces in pairs. Raw strings take the width
    // of the delimiter from the number of dollar signs before the quote.
    const count=i-start;
    const opens=state.end.length===1?count%2===1:count>=state.braces;
    return {end:i,state:opens?{kind:'expression',string:state,depth:0}:state};
  }
  function close(value,i,state){
    if(state.depth)return nestedBlock(value,i,state);
    if(state.end==='=end')return {end:value.length,state:/^=end(?=\s|$)/.test(value)?null:state};
    if(!state.escape&&!state.doubled&&!state.braces){
      const index=value.indexOf(state.end,i);
      return index<0?{end:value.length,state}:{end:index+state.end.length,state:null};
    }
    while(i<value.length){
      if(value[i]===state.escape){i+=2;continue}
      if(state.braces&&value[i]==='{')return interpolation(value,i,state);
      if(state.template&&value[i]==='$'&&value[i+1]==='{')return {end:i+2,state:{kind:'expression',string:state,depth:0}};
      if(!value.startsWith(state.end,i)){i++;continue}
      i+=state.end.length;
      if(state.doubled&&value[i]===state.end){i++;continue}
      return {end:i,state:null};
    }
    return {end:value.length,state:state.multi||i>value.length?state:null};
  }
  function brace(value,index,state){
    if(value[index]==='{')return {end:index+1,state:{...state,depth:state.depth+1}};
    if(state.depth)return {end:index+1,state:{...state,depth:state.depth-1}};
    const width=state.string.braces||1;
    if(value.startsWith('}'.repeat(width),index))return {end:index+width,state:state.string};
    return {end:index+1,state};
  }
  // In JavaScript a slash can begin a regular expression containing what
  // looks like a block opener. Only try a literal where an expression fits.
  const regexLiteral=/\/(?:\\.|\[(?:\\.|[^\]\\])*\]|[^\\/\[])+\/[dgimsuvy]*/y;
  function regexEnd(value,start){
    // The slash of a JSX closing tag belongs to the tag.
    if(value[start-1]==='<')return start+1;
    let prior=start-1;
    while(prior>=0&&/\s/.test(value[prior]))prior--;
    const returned=prior>=5&&value.startsWith('return',prior-5);
    if(prior>=0&&!/[({[=,:;!&|?<>]/.test(value[prior])&&!returned)return start+1;
    regexLiteral.lastIndex=start;
    return regexLiteral.test(value)?regexLiteral.lastIndex:start+1;
  }
  function scan(language,value,state,tokens){
    let i=0;
    while(i<value.length){
      if(state&&state.kind!=='expression'){
        const result=close(value,i,state);
        i=result.end;
        const property=tokens&&!tokens.compact&&state.kind==='string'&&!result.state&&following(value,i)===':';
        tokens?.add(i,property?'property':state.kind);
        state=result.state||state.parent||null;
        continue;
      }
      const pattern=state?expressions[language]||expressions.csharp:markers[language];
      pattern.lastIndex=i;
      const match=pattern.exec(value);
      let start=match?.index??value.length;
      if(match?.[0][0]==='"'&&(language==='csharp'||language==='razor')){
        while(start>i&&value[start-1]==='$')start--;
      }
      ordinary(value,i,start,tokens);
      tokens?.add(start);
      if(!match)break;
      i=pattern.lastIndex;
      const marker=value.slice(start,i);
      if(marker==='//'||marker==='#'||marker===';'){
        tokens?.add(value.length,'comment');
        return state;
      }
      if(marker==='{'||marker==='}'){
        const result=brace(value,start,state);
        i=result.end;
        state=result.state;
        tokens?.add(i,state.kind==='string'?'string':'');
        continue;
      }
      if(marker==='/'){
        i=regexEnd(value,start);
        tokens?.add(i,i>start+1?'string':'');
        continue;
      }
      if(language==='powershell'&&marker[0]==='\x60')continue;
      if(language==='shell'&&marker[0]==='\\')continue;
      // An apostrophe in running text does not open an attribute value.
      const markup=language==='markup'||language==='razor';
      if(markup&&marker==="'"&&/[\p{L}\p{N}]/u.test(value[start-1]||''))continue;
      const span=opening(marker,language);
      if(state)span.parent=state;
      state=span;
      // A lone quote at the end of an unfinished edit still colors that row.
      if(i<value.length)continue;
      tokens?.add(i,state.kind);
      if(state.kind==='string'&&!state.multi)return state.parent||null;
    }
    return state;
  }
  return {language,scan};
})();
