/* PageantVote "Why PageantVote" globe: a rotating dotted globe drawn on a canvas, in PageantVote gold.
   Ported from the Vantle homepage globe (Vantle/2026/pageantvote/assets/vantle/vantle-globe.js).
   LAND is a land mask (rows = latitude 84°N..-58°S in 2° steps, 180 columns = longitude -180..178°, hex bits). */
(function(){
var LAND=[
"000000000000000000000000000000000000000000000",
"000000000000ff01fff00000000000000000000000000",
"00000000002fffffffff0000000000000180000000000",
"00000000007fe1fffff8001fe000000003c0000000000",
"00000001dcd007fffff800000000038007fd7000f2000",
"0000001e00a0001ffff800000000083fffffffffffe00",
"0000003febefc01ffff000000000603fffffffffffffc",
"006f0041ffeffc0ffff000003c0030fffffffffffff10",
"e07ffffffffffc0fffc00003ffc0fbbffffffffffffef",
"f0ffffffffffbf0ffc000007fffffffffffffffffffff",
"fcfffffffffe1f07f03c001ffffffffffffffffffffff",
"b9ffffffffe03203c00000ffffffbfffffffffffffffe",
"01ffffffffc03c00400000fffffffffffffffffffe7d0",
"00ff83ffffe0ff000000106f3fffffffffffffff8c700",
"001e01fffffa7f800000387e7fffffffffffffff00f00",
"003000ffffffffc000007ffdfffffffffffbffff80e00",
"0000003ffffffff000007fffffffffffffffffffc0c00",
"00000037ffffffb0000003fffeffffffffffffffc0000",
"0000001fffffff3800001fffffffffffffffffff40000",
"0000000fffffff8800000fffffbf7fbffffffffe40000",
"0000000fffffff80000007fffcfefbfffffffffc40000",
"0000000ffffff80000007f1ffccf7ffffffffff8c0000",
"0000000ffffff00000007c02ffff3fffffffff8080000",
"0000000fffffe00000003c0e6ffe3fffffffffc180000",
"00000007ffffe000000023f0117ffffffffffec300000",
"00000007ffffc00000003ff0007ffffffffffcde00000",
"00000003ffffc00000007ffc40ffffffffffff3000000",
"00000000ffff000000007fffffffffffffbfff0000000",
"00000000ff8180000001fffffffffffffffffc0000000",
"000000005f80c0000001fffffffffffffffff80000000",
"000000003f8060000003ffffffbff07ffffff00000000",
"000000000f81e0000007fffffffff83fffffc00000000",
"000000000f9c40000007ffffffdff81ff1fd000000000",
"0000000001d800000007fffffffff00fc0fc000000000",
"00000000007a00000007ffffffff800780fe040000000",
"00000000001f00000007fffffffe0007807e070000000",
"00000000000208000007fffffff88007005e010000000",
"0000000000023f800003ffffffff8003006e0b0000000",
"000000000001ffc00001ffffffff0002802e118000000",
"0000000000003ff800007dffffff00000030180000000",
"0000000000003ffe0000007ffffe00000070f00000000",
"000000000000fffe0000001ffff800000039f00000000",
"000000000000ffff8000001ffff00000007fb00000000",
"000000000000ff3f8000001fffe00000001fe5ba00000",
"000000000000fffff000001ffff00000001fee0fe0000",
"000000000000fffffc00001fffe000000006e00fe0000",
"0000000000007ffff8000007ffe0000000003e83d8000",
"0000000000007fdff8000007fff000000000000684000",
"0000000000007ffff0000007fff100000000001e40000",
"0000000000007fbff000000fffe10000000000fe60000",
"0000000000005ffff000000fffe30000000001fee0000",
"0000000000000fffe000000fffc70000000003fff0000",
"0000000000000fffe000000fff870000000037fffc000",
"00000000000007ffc000000fff8e000000003ffff8000",
"00000000000003df0000000fff8e000000005b7ffc000",
"00000000000001ce00000007ff00000000003777fc000",
"000000000000084600000003fe00000000003579fc000",
"00000000000001d400000001fc0000000000377ffc000",
"0000000000000ef400000001f800000000003f07fc000",
"0000000000001ce8000000008000000000003807f8000",
"0000000000001fe0000000000000000000000000f8002",
"0000000000001fc000000000000000000000000020003",
"0000000000001f0000000000000000000000000000000",
"0000000000001f0000000000000000000000000000018",
"0000000000001e0000000000000000000000000000030",
"000000000000360000000000000000000000000000020",
"000000000000340000000000000000000000000000000",
"0000000000001c0000000000000000000000000000000",
"0000000000000c0000000000000000000000000000000",
"000000000000040000000000000000000000000000000",
"000000000000000000000000000000000000000000000",
"000000000000000000000000000000000000000000000"];
function landAt(lat,lon){
  var r=Math.round((84-lat)/2), c=Math.round((lon+180)/2)%180;
  if(r<0||r>=LAND.length) return false;
  var nib=parseInt(LAND[r].charAt(c>>2),16);
  return !!(nib & (8>>(c&3)));
}
var STEP=1.4, pts=[];
for(var lat=-58;lat<=84;lat+=STEP){
  var cl=Math.cos(lat*Math.PI/180), sl=Math.sin(lat*Math.PI/180);
  var n=Math.max(1,Math.round(360*cl/STEP));           // even spacing on the sphere
  for(var i=0;i<n;i++){
    var lon=-180+i*360/n;
    if(landAt(lat,lon)){var L=lon*Math.PI/180; pts.push(cl*Math.sin(L), sl, cl*Math.cos(L));}
  }
}
function init(canvas){
  var ctx=canvas.getContext('2d'), rot=-1.6, last=null, visible=true, raf=null;
  var tilt=0.32, ct=Math.cos(tilt), st=Math.sin(tilt);
  var reduce=window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  function size(){
    var dpr=Math.min(window.devicePixelRatio||1,2), w=canvas.clientWidth, h=canvas.clientHeight;
    canvas.width=Math.round(w*dpr); canvas.height=Math.round(h*dpr); ctx.setTransform(dpr,0,0,dpr,0,0);
  }
  function draw(){
    var w=canvas.clientWidth, h=canvas.clientHeight, R=Math.min(w,h)*0.46, cx=w/2, cy=h/2;
    ctx.clearRect(0,0,w,h);
    var g=ctx.createRadialGradient(cx-R*0.3,cy-R*0.35,R*0.1,cx,cy,R*1.08);
    g.addColorStop(0,'rgba(221,189,110,.16)'); g.addColorStop(.75,'rgba(114,85,34,.16)'); g.addColorStop(1,'rgba(40,28,10,0)');
    ctx.fillStyle=g; ctx.beginPath(); ctx.arc(cx,cy,R*1.08,0,Math.PI*2); ctx.fill();
    var cr=Math.cos(rot), sr=Math.sin(rot), d=Math.max(1.3,R*0.0085);
    for(var i=0;i<pts.length;i+=3){
      var x=pts[i], y=pts[i+1], z=pts[i+2];
      var x1=x*cr+z*sr, z1=-x*sr+z*cr;                  // spin around the axis
      var y2=y*ct-z1*st, z2=y*st+z1*ct;                  // tilt toward the viewer
      if(z2<=0.02) continue;
      var a=0.05+0.95*Math.pow(z2,1.4);
      ctx.fillStyle='rgba('+Math.round(184+56*z2)+','+Math.round(141+69*z2)+','+Math.round(52+98*z2)+','+a.toFixed(2)+')';
      ctx.fillRect(cx+x1*R-d/2, cy-y2*R-d/2, d, d);
    }
  }
  function frame(t){
    if(last!=null) rot+=Math.min(t-last,50)*0.00009;
    last=t; draw(); raf=visible?requestAnimationFrame(frame):null;
  }
  size(); draw();
  window.addEventListener('resize',function(){size();draw();});
  if(reduce) return;
  if('IntersectionObserver' in window){
    new IntersectionObserver(function(es){
      visible=es[0].isIntersecting; last=null;
      if(visible&&!raf) raf=requestAnimationFrame(frame);
    }).observe(canvas);
  } else raf=requestAnimationFrame(frame);
}
function start(){var c=document.querySelectorAll('canvas[data-pv-globe]');for(var i=0;i<c.length;i++)init(c[i]);}
if(document.readyState==='loading') document.addEventListener('DOMContentLoaded',start); else start();
})();
