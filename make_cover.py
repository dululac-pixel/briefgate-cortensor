#!/usr/bin/env python3
"""Render cover.jpg (1600x900) from current facts; no clipped boxes."""
from PIL import Image, ImageDraw, ImageFont
W,H=1600,900
BG,FG,TEAL,MUT=(5,6,15),(240,244,248),(0,240,255),(170,180,195)
MAG=(255,46,166)
S="/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
R="/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
def f(p,n): return ImageFont.truetype(p,n)
img=Image.new("RGB",(W,H),BG); d=ImageDraw.Draw(img)
for x in range(W):
 c=tuple(int(TEAL[i]+(MAG[i]-TEAL[i])*x/W) for i in range(3)); d.line([(x,0),(x,14)],fill=c); d.line([(x,H-14),(x,H)],fill=c)
d.text((80,70),"BriefGate",font=f(S,110),fill=FG)
d.text((84,205),"Hackathon brief auditor",font=f(S,44),fill=TEAL)
d.text((84,270),"Go / Watch / Kill · Cortensor Hackathon #5",font=f(R,34),fill=MUT)
d.rounded_rectangle([1080,80,1520,270],radius=24,fill=(6,60,45),outline=TEAL,width=3)
d.text((1115,105),"VERDICT: GO",font=f(S,52),fill=(110,231,183))
d.text((1115,175),"sample brief:",font=f(R,34),fill=FG)
d.text((1115,215),"11 pass · 0 warn · 0 fail",font=f(R,34),fill=FG)
d.text((80,365),"11 checks — evidence on every one, fix where needed",font=f(S,40),fill=FG)
checks=["prize rail","prize amounts","payout terms","entry fee","KYC timing","eligibility",
"deadline+TZ","required stack","submission items","submission channel","judging criteria"]
x,y=80,440
for c in checks:
    w=int(d.textlength(c,font=f(R,28)))+44
    if x+w>W-80: x,y=80,y+68
    d.rounded_rectangle([x,y,x+w,y+52],radius=26,fill=(25,35,60),outline=(90,120,200),width=2)
    d.text((x+22,y+9),c,font=f(R,28),fill=FG); x+=w+16
agents=[("prize_agent","3 checks"),("risk_agent","3 checks"),("submission_agent","5 checks"),("coordinator","11/11 merged")]
x=80; y=650
for name,sub in agents:
    d.rounded_rectangle([x,y,x+345,y+110],radius=18,fill=(18,28,42),outline=TEAL,width=2)
    d.text((x+24,y+18),name,font=f(S,30 if len(name)<15 else 27),fill=FG)
    d.text((x+24,y+62),sub,font=f(R,28),fill=TEAL); x+=365
d.text((80,800),"63 tests passing · real model run recorded (Groq qwen) · model narrates tool output only",font=f(R,29),fill=MUT)
img.save("cover.jpg",quality=92)
print("cover.jpg 1600x900")
