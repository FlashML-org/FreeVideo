// Sharing card geometry: the card is exactly as wide as the picture, so there are no bars at its sides (CEO 12-18).
// The picture keeps the video's shape in even sizes: about 1200 wide for landscape videos, about 900 for portrait
// ones, at most 1800 high; the strip below holds the details on one line, 96 high. The card stays inside the server's limits
// (comfy_share.layout: 320–1920 wide, 320–2400 high).
export function shareLayout(width,height) {
    const target=width>=height?1200:900;
    let h=Math.round(Math.min(1800,height*target/width)/2)*2, artWidth;
    while((artWidth=Math.round(h*width/height/2)*2)>target)h-=2;
    // A very tall, narrow picture is made 320 wide (the server's minimum) as long as it stays under 2200 high; only
    // past that does the card get bars, which no size the creation panel offers reaches.
    if(artWidth<320){h=Math.min(2200,Math.round(320*height/width/2)*2); artWidth=Math.round(h*width/height/2)*2;}
    // The strip is one line 96 high at every width (主美 12-18: the same sizes as a landscape card, never scaled).
    const w=Math.max(320,artWidth), footer=96;
    // A very wide picture leaves the card under the server's 320 minimum height: the strip takes up the rest.
    const strip=Math.max(footer,320-h);
    return {width:w,height:h+strip,rect:[Math.floor((w-artWidth)/2),0,artWidth,h],footer:strip};
}
