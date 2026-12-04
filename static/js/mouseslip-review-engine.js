function mouseslipVariantEvaluation(position,sideToMove){
    const saved={
        board:board,turn:currentTurn,ep:localEnPassant,rights:localCastlingRights,
        lastMove:lastMove,moves:gameMoves,intended:window.lastIntendedSquare,
        slip:window.lastSlipDetails,suppress:suppressMoveListRender
    };
    try{
        board=copyBoard(position);
        currentTurn=sideToMove;
        localEnPassant=null;
        localCastlingRights={whiteKing:false,whiteQueen:false,blackKing:false,blackQueen:false};
        lastMove=null;gameMoves=[];
        window.lastIntendedSquare=null;window.lastSlipDetails=null;
        suppressMoveListRender=true;
        // Use a bounded two-ply Mouseslip search. First rank all intended moves
        // by their expected slip outcome, then search the strongest six through
        // every equally likely slip outcome and the opponent's reply.
        const maximizing=sideToMove==="white";
        const candidates=allMovesFor(sideToMove).map(move=>({
            move,
            score:scoreBotIntendedMove(move,0)
        })).sort((a,b)=>maximizing?b.score-a.score:a.score-b.score).slice(0,6);
        if(!candidates.length)return evaluateBotPosition();
        let best=maximizing?-Infinity:Infinity;
        for(const candidate of candidates){
            const score=scoreBotIntendedMove(candidate.move,2);
            best=maximizing?Math.max(best,score):Math.min(best,score);
        }
        return best;
    }finally{
        board=saved.board;currentTurn=saved.turn;localEnPassant=saved.ep;
        localCastlingRights=saved.rights;lastMove=saved.lastMove;gameMoves=saved.moves;
        window.lastIntendedSquare=saved.intended;window.lastSlipDetails=saved.slip;
        suppressMoveListRender=saved.suppress;
    }
}

/* Mouseslip-aware review helpers. Review thresholds and win-chance approach are adapted
   from https://github.com/imrajyavardhan12/chess-review (GPL-3.0-or-later). */
function reviewCastlingRightsAt(ply){
    const rights={whiteKing:false,whiteQueen:false,blackKing:false,blackQueen:false};
    const starting=replayStates[0];
    // Replay records do not store FEN castling flags. Only infer rights when the
    // game demonstrably began from the normal initial position; custom positions
    // are treated conservatively so the review never invents castling rights.
    if(!Array.isArray(starting)||JSON.stringify(starting)!==JSON.stringify(initialBoard()))return rights;
    rights.whiteKing=rights.whiteQueen=rights.blackKing=rights.blackQueen=true;
    const disableRookRight=(square,color)=>{
        if(color==="white"&&square==="h1")rights.whiteKing=false;
        if(color==="white"&&square==="a1")rights.whiteQueen=false;
        if(color==="black"&&square==="h8")rights.blackKing=false;
        if(color==="black"&&square==="a8")rights.blackQueen=false;
    };
    for(let i=0;i<Math.min(Math.max(0,Number(ply)||0),replayMoves.length);i++){
        const move=replayMoves[i]||{};
        const from=String(move.from||""),to=String(move.to||"");
        const piece=String(move.piece||"");
        const color=move.color||(piece&&piece===piece.toUpperCase()?"white":"black");
        if(piece.toLowerCase()==="k"){
            rights[color+"King"]=false;rights[color+"Queen"]=false;
        }else if(piece.toLowerCase()==="r"){
            disableRookRight(from,color);
        }
        const captured=String(move.captured_piece||move.captured||"");
        if(captured.toLowerCase()==="r"){
            const capturedColor=color==="white"?"black":"white";
            disableRookRight(to,capturedColor);
        }
    }
    return rights;
}
function reviewWithPosition(position,side,callback,castlingRights=null){
    const saved={board:board,turn:currentTurn,ep:localEnPassant,rights:localCastlingRights,lastMove:lastMove,moves:gameMoves,intended:window.lastIntendedSquare,slip:window.lastSlipDetails,suppress:suppressMoveListRender};
    try{
        board=copyBoard(position);currentTurn=side;localEnPassant=null;
        localCastlingRights=castlingRights?{...castlingRights}:{whiteKing:false,whiteQueen:false,blackKing:false,blackQueen:false};
        lastMove=null;gameMoves=[];window.lastIntendedSquare=null;window.lastSlipDetails=null;suppressMoveListRender=true;
        return callback();
    }finally{
        board=saved.board;currentTurn=saved.turn;localEnPassant=saved.ep;localCastlingRights=saved.rights;
        lastMove=saved.lastMove;gameMoves=saved.moves;window.lastIntendedSquare=saved.intended;
        window.lastSlipDetails=saved.slip;suppressMoveListRender=saved.suppress;
    }
}
function reviewKingTrappedInternal(kingColor,attackingColor){
    let square=null;
    for(let r=0;r<8;r++)for(let c=0;c<8;c++)if(board[r][c]===(kingColor==="white"?"K":"k"))square=[r,c];
    if(!square)return false;
    const [r,c]=square,king=board[r][c],destinations=getLegalMoves(r,c);
    for(const [nr,nc] of destinations){
        const savedBoard=board;
        let attacked=false;
        try{
            board=copyBoard(savedBoard);
            board[r][c]=".";
            board[nr][nc]=king;
            attacked=allMovesFor(attackingColor).some(move=>move.to[0]===nr&&move.to[1]===nc);
        }finally{
            board=savedBoard;
        }
        if(!attacked)return false;
    }
    return true;
}
function reviewPositionFacts(position,side,ply=0){
    return reviewWithPosition(position,side,()=>{
        const enemy=side==="white"?"black":"white";
        let ownKing=null,enemyKing=null;
        for(let r=0;r<8;r++)for(let c=0;c<8;c++){
            if(board[r][c]===(side==="white"?"K":"k"))ownKing=[r,c];
            if(board[r][c]===(enemy==="white"?"K":"k"))enemyKing=[r,c];
        }
        const enemyMoves=allMovesFor(enemy);
        const ownKingInCheck=!!ownKing&&enemyMoves.some(move=>move.to[0]===ownKing[0]&&move.to[1]===ownKing[1]);
        const canCaptureKing=!!enemyKing&&allMovesFor(side).some(move=>move.to[0]===enemyKing[0]&&move.to[1]===enemyKing[1]);
        const opponentKingTrapped=!!enemyKing&&reviewKingTrappedInternal(enemy,side);
        return {ownKingInCheck,canCaptureKing,opponentKingTrapped};
    },reviewCastlingRightsAt(ply));
}
function reviewWinPercent(cp){
    return 50+50*(2/(1+Math.exp(-0.00368208*cp))-1);
}
function reviewWinningSacrifice(position,side,square,afterScore,ply=0){
    const moverScore=side==="white"?afterScore:-afterScore;
    if(!Number.isFinite(moverScore)||moverScore<2.5)return false;
    return reviewWithPosition(position,side==="white"?"black":"white",()=>{
        const file="abcdefgh".indexOf(String(square||"")[0]),rank=8-Number(String(square||"")[1]);
        if(rank<0||rank>7||file<0)return false;
        const piece=board[rank][file];
        if(piece==="."||colorOf(piece)!==side)return false;
        const values={p:1,n:3,b:3,r:5,q:9,k:100},value=values[piece.toLowerCase()]||0;
        if(value<3)return false;
        const enemy=side==="white"?"black":"white";
        const captures=allMovesFor(enemy).filter(move=>move.to[0]===rank&&move.to[1]===file&&
            (values[board[move.from[0]][move.from[1]].toLowerCase()]||0)<value);
        if(!captures.length)return false;
        // A sacrifice only qualifies if the opponent's strongest available
        // capture still leaves the mover clearly ahead in the Mouseslip estimate.
        let worstMoverScore=Infinity;
        for(const capture of captures){
            const afterCapture=copyBoard(board);
            let capturingPiece=afterCapture[capture.from[0]][capture.from[1]];
            afterCapture[capture.from[0]][capture.from[1]]=".";
            if(capturingPiece.toLowerCase()==="p"&&(rank===0||rank===7)){
                // Use the strongest promotion for the opponent when testing its
                // best capture response; this keeps the sacrifice test conservative.
                capturingPiece=side==="white"?"q":"Q";
            }
            afterCapture[rank][file]=capturingPiece;
            const score=mouseslipVariantEvaluation(afterCapture,side)/100;
            const moverPerspective=side==="white"?score:-score;
            worstMoverScore=Math.min(worstMoverScore,moverPerspective);
        }
        return worstMoverScore>=2.5;
    },reviewCastlingRightsAt(ply));
}


function reviewClassifyEngineMove({loss,matchesEngineBest,isBook,isWinningSacrifice,isGreatCandidate}){
    if(isBook)return "Book";
    if(!Number.isFinite(loss))return "Not evaluated";
    // A severe evaluation loss always wins over Best/Great/Brilliant heuristics.
    if(loss>20)return "Blunder";
    // These labels require both a top-engine move and a small evaluation loss.
    if(isWinningSacrifice&&matchesEngineBest&&loss<=2)return "Brilliant";
    if(isGreatCandidate&&matchesEngineBest&&loss<=2)return "Great";
    if(matchesEngineBest&&loss<=2)return "Best move";
    if(loss<=2)return "Excellent";
    if(loss<=5)return "Good move";
    if(loss<=10)return "Inaccuracy";
    if(loss<=20)return "Mistake";
    return "Blunder";
}
function reviewMoveName(uci){
    if(!/^[a-h][1-8][a-h][1-8][qrbn]?$/.test(String(uci||"")))return "";
    return uci.slice(0,2)+" → "+uci.slice(2,4)+(uci.length>4?"="+uci[4].toUpperCase():"");
}
function reviewOpening(moves){
    const book=[
        ["e2e4 e7e5 g1f3 b8c6 f1b5","Ruy Lopez"],
        ["e2e4 e7e5 g1f3 b8c6 f1c4","Italian Game"],
        ["e2e4 c7c5","Sicilian Defence"],
        ["e2e4 e7e6","French Defence"],
        ["e2e4 c7c6","Caro-Kann Defence"],
        ["d2d4 d7d5 c2c4","Queen's Gambit"],
        ["d2d4 g8f6 c2c4","Indian Defence"],
        ["e2e4 e7e5 f2f4","King's Gambit"],
        ["c2c4","English Opening"],
        ["g1f3","Réti Opening"]
    ];
    const sequence=moves.map(m=>String(m.from||"")+String(m.to||"")+(m.promotion||"")).join(" ");
    const match=book.filter(([line])=>sequence.startsWith(line)).sort((a,b)=>b[0].length-a[0].length)[0];
    return match?match[1]:"Unclassified opening";
}
function reviewGamePhase(position,ply){
    let nonPawnPieces=0;
    for(const row of position)for(const piece of row){
        if(/[nbrqNBRQ]/.test(piece))nonPawnPieces++;
    }
    if(nonPawnPieces<=6)return "Endgame";
    return Math.floor(ply/2)+1<=10?"Opening":"Middlegame";
}
function reviewAccuracyFromLoss(loss){
    if(!Number.isFinite(loss))return null;
    return Math.max(0,Math.min(100,103.1668*Math.exp(-0.04354*Math.max(0,loss))-3.1669));
}
function reviewGameAccuracy(wins,mine,totalMoves){
    if(!mine.length)return 0;
    const size=Math.max(2,Math.min(8,Math.floor(totalMoves/10)));
    const weights=mine.map(move=>{
        const window=wins.slice(Math.max(0,move.ply-1),move.ply-1+size);
        const mean=window.reduce((a,b)=>a+b,0)/(window.length||1);
        const deviation=window.length>1?Math.sqrt(window.reduce((sum,value)=>sum+(value-mean)**2,0)/window.length):0.5;
        return Math.max(0.5,Math.min(12,deviation));
    });
    const weightSum=weights.reduce((a,b)=>a+b,0);
    const weighted=mine.reduce((sum,move,index)=>sum+(weights[index]||0)*move.accuracy,0)/weightSum;
    const harmonic=mine.length/mine.reduce((sum,move)=>sum+1/Math.max(move.accuracy,0.01),0);
    return (weighted+harmonic)/2;
}
function reviewFenKey(position,ply){
    return replayBoardToAnalysisFen(position,ply).split(" ").slice(0,2).join(" ");
}
function reviewIsBookPosition(openingBook,position,ply){
    if(!openingBook||!position)return false;
    const key=reviewFenKey(position,ply);
    const positions=openingBook.positions;
    const exactMatch=!!positions&&(typeof positions.has==="function"?positions.has(key):
        Array.isArray(positions)&&positions.includes(key));
    if(exactMatch)return true;
    // Replay records can occasionally carry an incorrect side-to-move flag.
    // The opening reference is still useful when the exact same board layout
    // appears in the book; castling and en-passant rights are already omitted.
    const placement=key.split(" ")[0];
    const placementPositions=openingBook.placementPositions;
    return !!placementPositions&&(typeof placementPositions.has==="function"
        ?placementPositions.has(placement)
        :Array.isArray(placementPositions)&&placementPositions.includes(placement));
}

async function analyseReplay(){
    const panel=document.getElementById("analysisPanel");
    const status=document.getElementById("analysisStatus");
    const results=document.getElementById("analysisResults");
    if(!replayMoves.length){
        panel.classList.remove("hidden");
        status.textContent="There are no moves to analyse.";
        results.innerHTML="";
        return;
    }
    panel.classList.remove("hidden");
    results.innerHTML="";
    replayReviewAnnotations=[];
    renderReplay();
    status.textContent="Starting Stockfish...";
    let worker=null;
    try{
        worker=new Worker("/static/stockfish-worker.js");
        await new Promise((resolve,reject)=>{
            const timer=setTimeout(()=>reject(new Error("Stockfish took too long to start.")),20000);
            worker.onerror=()=>{clearTimeout(timer);reject(new Error("Stockfish could not start. Please refresh and try again."));};
            worker.onmessage=event=>{
                const line=String(event.data||"").trim();
                if(line==="uciok")worker.postMessage("isready");
                if(line==="readyok"){clearTimeout(timer);worker.postMessage("setoption name MultiPV value 2");resolve();}
            };
            worker.postMessage("uci");
        });
        let openingBook={positions:new Set(),placementPositions:new Set(),named:{}};
        try{
            const bookResponse=await fetch("/static/openings-review.json?v=20261204-bookfix2",{cache:"no-store"});
            if(bookResponse.ok){
                const bookData=await bookResponse.json();
                const positions=new Set(bookData.positions||[]);
                openingBook={
                    positions,
                    placementPositions:new Set(Array.from(positions,key=>String(key).split(" ")[0])),
                    named:bookData.named||{}
                };
            }
        }catch(bookError){console.warn("Opening book unavailable:",bookError);}
        const openingMatches=[];
        for(let ply=0;ply<Math.min(replayStates.length,31);ply++){
            const key=reviewFenKey(replayStates[ply],ply);
            if(openingBook.named[key])openingMatches.push(openingBook.named[key][1]);
        }
        const openingName=openingMatches.length?openingMatches[openingMatches.length-1]:"Unclassified opening";
        const scores=[],secondScores=[],bestMoves=[],secondMoves=[],annotations=[];
        for(let ply=0;ply<replayStates.length;ply++){
            const position=replayStates[ply];
            const hasWhiteKing=position.some(row=>row.includes("K"));
            const hasBlackKing=position.some(row=>row.includes("k"));
            if(!hasWhiteKing||!hasBlackKing){scores.push(null);secondScores.push(null);bestMoves.push(null);secondMoves.push(null);continue;}
            status.textContent="Analysing position "+(ply+1)+" of "+replayStates.length+"...";
            const fen=replayBoardToAnalysisFen(position,ply);
            const engineResult=await new Promise((resolve,reject)=>{
                const latest={1:null,2:null},pvMoves={1:null,2:null};
                const timer=setTimeout(()=>reject(new Error("Stockfish analysis timed out at position "+(ply+1)+".")),15000);
                worker.onmessage=event=>{
                    const line=String(event.data||"").trim();
                    if(line.startsWith("info ")&&line.includes(" score ")){
                        const pvMatch=line.match(/ multipv (\d+)/);
                        const pvIndex=pvMatch?Number(pvMatch[1]):1;
                        const match=line.match(/ score (cp|mate) (-?\d+)/);
                        if(match&&pvIndex<=2)latest[pvIndex]=analysisScoreToNumber(match[1],match[2]);
                        const pv=line.match(/\s+pv\s+([a-h][1-8][a-h][1-8][qrbn]?)/);
                        if(pv&&pvIndex<=2)pvMoves[pvIndex]=pv[1];
                    }else if(line.startsWith("bestmove ")){
                        clearTimeout(timer);
                        resolve({score:latest[1],secondScore:latest[2],bestMove:line.split(/\s+/)[1]||pvMoves[1]||null,secondMove:pvMoves[2]||null});
                    }
                };
                worker.postMessage("position fen "+fen);
                worker.postMessage("go depth 10");
            });
            const sideToMove=ply%2===0?replayStartingSide:(replayStartingSide==="white"?"black":"white");
            scores.push(engineResult.score===null?null:engineResult.score*(sideToMove==="white"?1:-1));
            secondScores.push(engineResult.secondScore===null?null:engineResult.secondScore*(sideToMove==="white"?1:-1));
            bestMoves.push(engineResult.bestMove);
            secondMoves.push(engineResult.secondMove);
        }

        // This separate estimate uses the actual Mouseslip move generator. It is
        // deliberately labelled as an estimate, not as a full variant engine.
        const variantScores=[];
        for(let ply=0;ply<replayStates.length;ply++){
            const position=replayStates[ply];
            if(!position.some(row=>row.includes("K"))||!position.some(row=>row.includes("k"))){
                variantScores.push(null);continue;
            }
            const side=ply%2===0?replayStartingSide:(replayStartingSide==="white"?"black":"white");
            variantScores.push(mouseslipVariantEvaluation(position,side)/100);
        }

        const intendedScores={};
        for(let index=0;index<replayMoves.length;index++){
            const move=replayMoves[index]||{};
            const intendedPosition=move.intended_fen_board;
            if(!move.slipped||!Array.isArray(intendedPosition)||intendedPosition.length!==8)continue;
            if(!intendedPosition.some(row=>row.includes("K"))||!intendedPosition.some(row=>row.includes("k")))continue;
            status.textContent="Comparing actual mouseslip moves with intended destinations...";
            const fen=replayBoardToAnalysisFen(intendedPosition,index+1);
            const score=await new Promise((resolve,reject)=>{
                let latest=null;
                const timer=setTimeout(()=>reject(new Error("No-slip comparison timed out.")),15000);
                worker.onmessage=event=>{
                    const line=String(event.data||"").trim();
                    if(line.startsWith("info ")&&line.includes(" score ")){
                        const match=line.match(/ score (cp|mate) (-?\d+)/);
                        if(match)latest=analysisScoreToNumber(match[1],match[2]);
                    }else if(line.startsWith("bestmove ")){
                        clearTimeout(timer);resolve(latest);
                    }
                };
                worker.postMessage("position fen "+fen);
                worker.postMessage("go depth 10");
            });
            const mover=index%2===0?replayStartingSide:(replayStartingSide==="white"?"black":"white");
            const sideToMove=mover==="white"?"black":"white";
            intendedScores[index]=score===null?null:score*(sideToMove==="white"?1:-1);
        }

        const pieceNames={p:"Pawn",n:"Knight",b:"Bishop",r:"Rook",q:"Queen",k:"King"};
        const rows=[];
        let analysed=0,bestCount=0,excellent=0,good=0,blunders=0,mistakes=0,inaccuracies=0,slippedCount=0,missCount=0,brilliantCount=0,greatCount=0,bookCount=0;
        const accuracyBySide={white:[],black:[]},phaseStats={"Opening":[],"Middlegame":[],"Endgame":[]};
        const winSeries=variantScores.map((value,index)=>value===null?reviewWinPercent((scores[index]||0)*100):reviewWinPercent(value*100));
        const graphValues=scores.filter(value=>value!==null&&Number.isFinite(value));
        const graphMax=Math.max(3,...graphValues.map(value=>Math.abs(value)));
        const graphBars=scores.map((value,index)=>{
            if(value===null)return '<span title="King captured / position not evaluated" class="review-graph-gap"></span>';
            const height=Math.max(3,Math.round(Math.min(100,Math.abs(value)/graphMax*100)));
            const positive=value>=0;
            return '<span title="Position '+index+': '+(positive?"+":"")+value.toFixed(1)+' for White" class="review-graph-bar '+(positive?"white-edge":"black-edge")+'" style="height:'+height+'%"></span>';
        }).join("");
        for(let index=0;index<replayMoves.length;index++){
            const move=replayMoves[index]||{};
            const before=scores[index],after=scores[index+1];
            const mover=(index%2===0?replayStartingSide:(replayStartingSide==="white"?"black":"white"));
            const moverName=mover==="white"?"White":"Black";
            const piece=pieceNames[String(move.piece||"").toLowerCase()]||"Piece";
            const actualFrom=move.from||"?",actualTo=move.to||"?";
            const capturedKing=String(move.captured_piece||"").toLowerCase()==="k"||
                (replayStates[index+1]&&!(replayStates[index+1].some(row=>row.includes(mover==="white"?"k":"K"))));
            let label="Not evaluated",explanation="The engine could not evaluate this position.";
            let loss=null,accuracy=null;
            const beforeFacts=reviewPositionFacts(replayStates[index],mover,index);
            const afterFacts=replayStates[index+1]?reviewPositionFacts(replayStates[index+1],mover,index+1):{ownKingInCheck:false,canCaptureKing:false,opponentKingTrapped:false};
            // A Book move is recognised from the resulting position, even when
            // Stockfish has no usable score for that position.
            const isBookMove=reviewIsBookPosition(openingBook,replayStates[index+1],index+1);
            const playedUci=String(move.from||"")+String(move.to||"")+(move.promotion?String(move.promotion).toLowerCase():"");
            const matchesEngineBest=!!bestMoves[index]&&playedUci===bestMoves[index];
            if(capturedKing){
                label="Best move";
                explanation="You captured the opponent’s king! King capture wins immediately, even if your own king was under attack.";
                bestCount++;analysed++;
            }else if(afterFacts.ownKingInCheck){
                label="Blunder";
                explanation="Your king is in check after this move. In Mouseslip Chess, leaving your king capturable is a blunder.";
                blunders++;analysed++;
            }else if(beforeFacts.canCaptureKing){
                label="Miss";
                explanation="You had a legal move that could capture the opponent’s king, but you did not take it. That was a winning opportunity.";
                missCount++;analysed++;
            }else if(afterFacts.opponentKingTrapped){
                label="Good move";
                explanation="The opponent’s king has no safe escape squares. You kept the king trapped.";
                good++;analysed++;
            }else if(isBookMove){
                label="Book";
                explanation="This move reaches a position in the opening-book reference database.";
                accuracy=100;
                bookCount++;analysed++;
            }else if(before!==null&&after!==null){
                const variantBefore=variantScores[index],variantAfter=variantScores[index+1];
                // Chess.com-style move quality is based on Stockfish's before/after
                // evaluation, not the separate low-depth Mouseslip estimate.
                const beforeChance=reviewWinPercent((mover==="white"?before:-before)*100);
                const afterChance=reviewWinPercent((mover==="white"?after:-after)*100);
                loss=Math.max(0,beforeChance-afterChance);
                accuracy=reviewAccuracyFromLoss(loss);
                analysed++;
                const isBook=false;
                const isWinningSacrifice=variantAfter!==null&&variantAfter!==undefined&&
                    reviewWinningSacrifice(replayStates[index+1],mover,actualTo,variantAfter,index+1);
                const second=secondScores[index];
                let greatGap=null,isGreatCandidate=false;
                if(matchesEngineBest&&second!==null&&second!==undefined){
                    const bestForMover=mover==="white"?before:-before;
                    const secondForMover=mover==="white"?second:-second;
                    greatGap=reviewWinPercent(bestForMover*100)-reviewWinPercent(secondForMover*100);
                    const positionChance=reviewWinPercent(bestForMover*100);
                    const prevMove=replayMoves[index-1];
                    const isRecapture=!!(prevMove&&prevMove.captured_piece&&prevMove.captured_piece!=="."&&prevMove.to===move.to&&move.captured_piece&&move.captured_piece!==".");
                    isGreatCandidate=greatGap>=20&&positionChance>=25&&positionChance<=75&&!isRecapture;
                }
                label=reviewClassifyEngineMove({
                    loss,
                    matchesEngineBest,
                    isBook,
                    isWinningSacrifice,
                    isGreatCandidate
                });
                if(label==="Book"){
                    explanation="This position matches the CC0 opening reference database.";
                    bookCount++;
                }else if(label==="Brilliant"){
                    explanation="A winning sacrifice confirmed by the Mouseslip position estimate and Stockfish's top-move analysis.";
                    brilliantCount++;
                }else if(label==="Great"){
                    explanation="A standout Stockfish top move in a contested position; the played move also retained the evaluation.";
                    greatCount++;
                }else if(label==="Best move"){
                    explanation="This is Stockfish's top move, and the resulting position retained the evaluation.";
                    bestCount++;
                }else if(label==="Excellent"){
                    explanation="You gave up very little win chance according to Stockfish's evaluation.";
                    excellent++;
                }else if(label==="Good move"){
                    explanation="A sound move that gave up only a small amount of estimated win chance.";
                    good++;
                }else if(label==="Inaccuracy"){
                    explanation="This gave away some win chance. Compare it with Stockfish's suggestion.";
                    inaccuracies++;
                }else if(label==="Mistake"){
                    explanation="This noticeably reduced your estimated win chance.";
                    mistakes++;
                }else if(label==="Blunder"){
                    explanation="This caused a large loss of win chance according to Stockfish.";
                    blunders++;
                }
            }
            if(accuracy===null){
                if(["Best move","Great","Brilliant","Book","Good move"].includes(label))accuracy=100;
                else if(["Miss","Blunder"].includes(label))accuracy=0;
            }
            if(accuracy!==null){
                const entry={ply:index+1,accuracy};
                accuracyBySide[mover].push(entry);
                phaseStats[reviewGamePhase(replayStates[index],index)].push(entry);
            }
            annotations[index]={label,explanation};
            const evalText=after===null?"Not evaluated":(after>0?"+":"")+after.toFixed(1);
            const best=bestMoves[index]||"",second=secondMoves[index]||"";
            const bestText=best?"Stockfish top suggestion: "+reviewMoveName(best)+".":"";
            const alternativeText=second?"Alternative engine move: "+reviewMoveName(second)+".":"";
            const accuracyText=accuracy===null?"":"Estimated move accuracy: "+accuracy.toFixed(0)+"%.";
            const slipText=move.slipped?"Mouseslip: you intended "+(move.intended_to||"an unknown square")+" but the move actually landed on "+actualTo+".":"";
            let slipImpactText="";
            if(move.slipped){
                slippedCount++;
                if(intendedScores[index]!==undefined&&intendedScores[index]!==null&&after!==null){
                    const actualForMover=(mover==="white"?after:-after);
                    const intendedForMover=(mover==="white"?intendedScores[index]:-intendedScores[index]);
                    const impact=intendedForMover-actualForMover;
                    slipImpactText=impact>=0.15?"The slip is estimated to have cost "+impact.toFixed(1)+" pawns.":impact<=-0.15?"The slipped destination is estimated to have gained "+Math.abs(impact).toFixed(1)+" pawns.":"The intended and actual destinations had similar estimated evaluations.";
                }else slipImpactText="The slip impact could not be compared by the standard-chess engine.";
            }
            const variantBefore=variantScores[index],variantAfter=variantScores[index+1];
            let variantText="";
            if(!capturedKing&&variantBefore!==null&&variantBefore!==undefined&&variantAfter!==null&&variantAfter!==undefined){
                const change=mover==="white"?variantAfter-variantBefore:variantBefore-variantAfter;
                variantText=" Mouseslip one-ply estimate: "+(change>0?"+":"")+change.toFixed(1)+" pawns for the mover.";
            }
            const eligible=Array.isArray(move.eligible_destinations)?move.eligible_destinations:[];
            const odds=Number(move.slip_probability||0);
            const eligibleText=eligible.length?"Possible slip destinations: "+eligible.join(", ")+(odds>0?". Recorded chance per destination: "+(odds*100).toFixed(1)+"%.":"."):"";
            const detail=[explanation,bestText,alternativeText,accuracyText,slipText,slipImpactText,eligibleText].filter(Boolean).join(" ");
            rows.push('<article class="match-card review-move-card"><div class="review-move-heading"><strong>Move '+(index+1)+' · '+moverName+' '+piece+': '+escapeHTML(actualFrom)+' → '+escapeHTML(actualTo)+'</strong><span class="review-grade">'+escapeHTML(label)+'</span></div><p>'+escapeHTML(detail)+'</p><small>Position after move: '+escapeHTML(evalText)+' from White’s perspective.'+escapeHTML(variantText)+'</small></article>');
        }
        const average=list=>list.length?list.reduce((a,b)=>a+b,0)/list.length:null;
        const overallAccuracy=average([...accuracyBySide.white,...accuracyBySide.black].map(item=>item.accuracy));
        const whiteAccuracy=reviewGameAccuracy(winSeries,accuracyBySide.white,replayMoves.length);
        const blackAccuracy=reviewGameAccuracy(winSeries,accuracyBySide.black,replayMoves.length);
        const phaseSummary=Object.entries(phaseStats).filter(([,values])=>values.length).map(([phase,values])=>
            '<div class="stat-card">'+phase+' accuracy<strong>'+average(values.map(item=>item.accuracy)).toFixed(0)+'%</strong></div>'
        ).join("");
        const performanceSummary='<section class="match-card"><h3>Performance summary</h3>'+
            '<div class="stat-grid">'+
            '<div class="stat-card">Estimated overall accuracy<strong>'+(overallAccuracy===null?"—":overallAccuracy.toFixed(0)+"%")+'</strong></div>'+
            '<div class="stat-card">White accuracy<strong>'+(whiteAccuracy===null?"—":whiteAccuracy.toFixed(0)+"%")+'</strong></div>'+
            '<div class="stat-card">Black accuracy<strong>'+(blackAccuracy===null?"—":blackAccuracy.toFixed(0)+"%")+'</strong></div>'+
            phaseSummary+'</div><p>Opening identified: '+escapeHTML(openingName)+'. Accuracy is an original estimate based on the Mouseslip position evaluation, not Chess.com’s proprietary accuracy formula.</p></section>';
        replayReviewAnnotations=annotations;
        renderReplay();
        const graph='<section class="match-card review-graph-card"><strong>Evaluation graph</strong><p class="muted">Estimated position evaluation from White’s perspective. Bars above the centre favour White; below favour Black.</p><div class="review-graph"><div class="review-graph-zero"></div>'+graphBars+'</div><div class="review-graph-labels"><span>Start</span><span>Move '+replayMoves.length+'</span></div></section>';
        results.innerHTML=performanceSummary+'<div class="stat-grid">'+
            '<div class="stat-card">Analysed moves<strong>'+analysed+'</strong></div>'+
            '<div class="stat-card">Book moves<strong>'+bookCount+'</strong></div>'+
            '<div class="stat-card">Best moves<strong>'+bestCount+'</strong></div>'+
            '<div class="stat-card">Great<strong>'+greatCount+'</strong></div>'+
            '<div class="stat-card">Brilliant<strong>'+brilliantCount+'</strong></div>'+
            '<div class="stat-card">Misses<strong>'+missCount+'</strong></div>'+
            '<div class="stat-card">Excellent<strong>'+excellent+'</strong></div>'+
            '<div class="stat-card">Good moves<strong>'+good+'</strong></div>'+
            '<div class="stat-card">Inaccuracies<strong>'+inaccuracies+'</strong></div>'+
            '<div class="stat-card">Mistakes<strong>'+mistakes+'</strong></div>'+
            '<div class="stat-card">Blunders<strong>'+blunders+'</strong></div>'+
            '<div class="stat-card">Mouseslips<strong>'+slippedCount+'</strong></div></div>'+graph+
            '<p class="muted">Review notes: king-capture opportunities, king safety and trapped-king checks use Mouseslip rules. Move accuracy follows the upstream published win-chance accuracy formula, applied to a bounded two-ply Mouseslip heuristic where available; game accuracy uses volatility-weighted and harmonic aggregation. Opening names and Book labels use a CC0 Lichess opening reference (matching board and side-to-move, without castling/en-passant rights). Stockfish best/alternative suggestions and the evaluation graph remain a standard-chess baseline; Brilliant and Great are heuristics, not Chess.com’s proprietary classifications.</p>'+rows.join("");
        status.textContent="Game review complete. The actual destination is reviewed, with Mouseslip king-capture and king-safety rules taking priority.";
        if(currentUser&&replayMatchId&&!String(replayMatchId).startsWith("bot-")){
            api("/api/mega/analysis/"+encodeURIComponent(replayMatchId),{
                method:"POST",body:JSON.stringify({analysis:{
                    analysed_moves:analysed,inaccuracies,mistakes,blunders,
                    slip_comparisons:Object.entries(intendedScores).map(([index,score])=>({move_index:Number(index)+1,intended_score:score}))
                }})
            }).catch(()=>{});
        }
    }catch(error){
        status.textContent="Analysis could not be completed: "+error.message;
    }finally{
        if(worker)worker.terminate();
    }
}
async function copyReplayLink(){
    if(!replayMatchId)return;
    const link=window.location.origin+window.location.pathname+"?replay="+encodeURIComponent(replayMatchId);
    const status=document.getElementById("replayShareStatus");
    try{
        await navigator.clipboard.writeText(link);
        status.textContent="Replay link copied! Anyone with the link can watch this game.";
    }catch(error){
        window.prompt("Copy this replay link:",link);
        status.textContent="Copy the link above to share this game.";
    }
}
