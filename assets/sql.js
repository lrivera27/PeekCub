'use strict';

// Work on original source ranges. The diff renderer owns word changes,
// search hits and escaping, including inside comments and quoted strings.
const sqlSyntax=(()=>{
  const words=value=>new Set(value.trim().split(/\s+/));
  const keywords=words(`
    ADD ALL ALTER ANALYZE AND ANY APPLY AS ASC AT AUTHORIZATION BACKUP BETWEEN BY CASCADE CHECK
    CLUSTERED COLLATE COLUMN COMMENT COMMIT CONCURRENTLY CONSTRAINT CREATE CROSS CURRENT CURSOR
    DATABASE DECLARE DEFAULT DELETE DESC DISTINCT DROP DUPLICATE EXCEPT EXEC EXECUTE EXISTS EXPLAIN
    EXTENSION FETCH FILTER FIRST FOLLOWING FOR FOREIGN FROM FULL FUNCTION GENERATED GO GRANT GROUP
    GROUPING HAVING IDENTITY IGNORE IN INCLUDE INDEX INNER INSERT INTERSECT INTO IS JOIN KEY LANGUAGE
    LATERAL LEFT LIKE ILIKE LIMIT LOCK MATERIALIZED MERGE NATURAL NEXT NO NONCLUSTERED NOT NULLS
    OFFSET ON ONLY OR ORDER OUT OUTER OUTPUT OVER PARTITION PERCENT PIVOT PRAGMA PRECEDING PRIMARY
    PROC PROCEDURE RANGE RECURSIVE REFERENCES RENAME REPLACE RESTRICT RETURNING REVOKE RIGHT ROLE
    ROLLBACK ROW ROWS SAVEPOINT SCHEMA SELECT SEQUENCE SET SOME TABLE TEMP TEMPORARY TO TOP TRAN
    TRANSACTION TRIGGER TRUNCATE UNION UNIQUE UNPIVOT UPDATE USE USER USING VALUES VIEW WHERE WINDOW
    WITH WITHIN WITHOUT ZONE CONFLICT DO NOTHING MATCHED SOURCE TARGET UNBOUNDED CURRENT_TIMESTAMP
    CURRENT_DATE CURRENT_TIME NOCOUNT XACT_ABORT ANSI_NULLS QUOTED_IDENTIFIER READ WRITE UNCOMMITTED
    COMMITTED SERIALIZABLE ISOLATION LEVEL DETERMINISTIC DELIMITER BEFORE AFTER INSTEAD OF EACH
  `);
  const controls=words('BEGIN BREAK CASE CATCH CONTINUE ELSE ELSIF END EXCEPTION IF LOOP RAISE RETURN RETURNS THEN THROW TRY WHEN WHILE');
  const types=words(`
    BIGINT BIGSERIAL BINARY BIT BLOB BOOL BOOLEAN BYTEA CHAR CHARACTER CLOB DATE DATETIME DATETIME2
    DATETIMEOFFSET DEC DECIMAL DOUBLE ENUM FLOAT IMAGE INT INTEGER INTERVAL JSON JSONB LONG MONEY NCHAR
    NTEXT NUMERIC NVARCHAR NUMBER PRECISION REAL ROWVERSION SERIAL SMALLDATETIME SMALLINT SMALLMONEY
    SQL_VARIANT TEXT TIME TIMESTAMP TIMESTAMPTZ TINYINT UNIQUEIDENTIFIER UUID VARBINARY VARCHAR VARCHAR2
    VARYING XML YEAR
  `);
  const literals=words('NULL TRUE FALSE UNKNOWN');
  const identifiers=/[@#]{1,2}[\p{L}\p{N}_$#@]+|:[\p{L}_][\p{L}\p{N}_$]*|\$\d+|[\p{L}_][\p{L}\p{N}_$]*/uy;
  const numbers=/0x[\da-f]+|(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?/iy;
  const quotes=/\$[a-z_][a-z_0-9]*\$|\$\$/iy;

  function wordKind(word,value,end){
    if(/^[@#:$]/.test(word))return 'property';
    const key=word.toUpperCase();
    if(keywords.has(key))return 'keyword';
    if(controls.has(key))return 'control';
    if(types.has(key))return 'type';
    if(literals.has(key))return 'literal';
    while(end<value.length&&/\s/.test(value[end]))end++;
    return value[end]==='('?'method':'';
  }

  // A number counts nested block comments. A string identifies a quoted
  // value or identifier that spans physical lines.
  const quoteKind=state=>state==="'"||state==="E'"||state[0]==='$'?'string':'property';
  const delimiters=/['"\x60\[$]|\/\*|--|#\s|\b(?:AS|DO|DELIMITER)\b/i;
  const blockMarker=/\/\*|\*\//g;
  const bodyPrefix=/^(?:AS|DO|DELIMITER)$/i;
  function scan(value,context,tokens){
    const longLine=value.length>3500;
    // Long generated rows still need comment ranges and their ending state.
    // Skip scanning only when nothing can start a comment or change that state.
    if(!context&&(!tokens||longLine)&&!delimiters.test(value)){
      if(tokens&&value.length)tokens.push({end:value.length,kind:''});
      return null;
    }
    let state=context?.token??null,body=context?.body||'',expectBody=context?.expectBody||false;
    let i=0,start=0;
    function emit(end,kind=''){
      if(tokens&&end>start){
        if(longLine&&(kind!=='comment'||tokens.length>=2048))kind='';
        if(longLine&&tokens.at(-1)?.kind===kind)tokens[tokens.length-1].end=end;
        else tokens.push({end,kind});
      }
      i=start=end;
    }
    while(i<value.length){
      if(typeof state==='number'){
        blockMarker.lastIndex=i;
        while(state){
          const marker=blockMarker.exec(value);
          if(!marker){i=value.length;break}
          state+=marker[0]==='/*'?1:-1;
          i=blockMarker.lastIndex;
        }
        if(!state)state=null;
        emit(i,'comment');
        continue;
      }
      if(state){
        const kind=quoteKind(state);
        const delimiter=state==="E'"?"'":state;
        while(i<value.length){
          const close=value.indexOf(delimiter,i);
          if(close<0){i=value.length;break}
          i=close+delimiter.length;
          if(state==="E'"){
            let slash=close;
            while(slash>0&&value[slash-1]==='\\')slash--;
            if((close-slash)%2)continue;
          }
          if(delimiter.length===1&&value[i]===delimiter){i++;continue}
          state=null;
          break;
        }
        emit(i,kind);
        continue;
      }
      const ch=value[i],next=value[i+1];
      if(value.startsWith('--',i)||ch==='#'&&/\s/.test(next)){
        emit(value.length,'comment');
        break;
      }
      if(value.startsWith('/*',i)){state=1;i+=2;continue}
      if(/\s/.test(ch)){
        do{i++}while(i<value.length&&/\s/.test(value[i]));
        emit(i);
        continue;
      }
      const opening=expectBody;
      expectBody=false;
      if((ch==='E'||ch==='e')&&next==="'"){state="E'";i+=2;continue}
      if((ch==='N'||ch==='n')&&next==="'"){state="'";i+=2;continue}
      if(ch==="'"||ch==='"'||ch==='['||ch==='\x60'){
        state=ch==='['?']':ch;
        i++;
        continue;
      }
      if(ch==='$'){
        quotes.lastIndex=i;
        const tag=quotes.exec(value);
        // AS $tag$ and DO $$ introduce code. An ordinary dollar-quoted
        // value remains a string, including any apparent comment markers.
        if(tag&&(body===tag[0]||opening&&!body)){
          body=body?'':tag[0];
          emit(quotes.lastIndex,'string');
          continue;
        }
        if(tag){state=tag[0];i=quotes.lastIndex;continue}
      }
      identifiers.lastIndex=i;
      const name=identifiers.exec(value);
      if(name){
        // MySQL procedures often end with END$$, without a space.
        const word=body&&name[0].endsWith(body)?name[0].slice(0,-body.length):name[0];
        const end=i+word.length;
        expectBody=!body&&bodyPrefix.test(word);
        emit(end,tokens&&!longLine?wordKind(word,value,end):'');
        continue;
      }
      numbers.lastIndex=i;
      const number=numbers.exec(value);
      if(number){emit(numbers.lastIndex,'literal');continue}
      // PostgreSQL's cast operator isn't the start of a named parameter.
      emit(i+(ch===':'&&next===':'||value.codePointAt(i)>0xffff?2:1));
    }
    if(start<i)emit(i,typeof state==='number'?'comment':quoteKind(state));
    if(context&&context.token===state&&context.body===body&&context.expectBody===expectBody)return context;
    return state||body||expectBody?{token:state,body,expectBody}:null;
  }

  return {scan};
})();
