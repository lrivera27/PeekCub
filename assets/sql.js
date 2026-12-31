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
  function scan(value,state,tokens){
    // Fast-forward virtualized rows that cannot open a multiline token.
    if(!tokens&&!state&&!/['"\x60\[$]|\/\*/.test(value))return null;
    let i=0,start=0;
    function emit(end,kind=''){
      if(tokens&&end>start)tokens.push({end,kind});
      i=start=end;
    }
    while(i<value.length){
      if(typeof state==='number'){
        while(i<value.length&&state){
          if(value.startsWith('/*',i)){state++;i+=2}
          else if(value.startsWith('*/',i)){state--;i+=2}
          else i++;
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
        if(tag){state=tag[0];i=quotes.lastIndex;continue}
      }
      identifiers.lastIndex=i;
      const name=identifiers.exec(value);
      if(name){
        const end=identifiers.lastIndex;
        emit(end,tokens?wordKind(name[0],value,end):'');
        continue;
      }
      numbers.lastIndex=i;
      const number=numbers.exec(value);
      if(number){emit(numbers.lastIndex,'literal');continue}
      // PostgreSQL's cast operator isn't the start of a named parameter.
      emit(i+(ch===':'&&next===':'||value.codePointAt(i)>0xffff?2:1));
    }
    if(start<i)emit(i,typeof state==='number'?'comment':quoteKind(state));
    return state;
  }

  return {scan};
})();
