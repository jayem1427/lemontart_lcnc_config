/* Harness for test_cmdsmooth.py: stand-ins for the HAL pins, then random inputs. */
#include <stdio.h>
#include <stdlib.h>
#include <math.h>
#include <string.h>
#define personality 4
static long period=1000000; static double hist[1800],kern[200],lag,t1_used=-1,t2_used=-1; static int jstill[9],bypass[9],ready,taps=1,head,still,filtering,started;
static double I[9],O[9],time1,time2,delay_ms; static int EN[9],HO[9],on,active,keep_path,keep_used;
#define in(i) I[i]
#define out(i) O[i]
#define enable(i) EN[i]
#define homing(i) HO[i]
#define FUNCTION(x) static void step(void)
#include "cmdsmooth_body.inc"

static double R(){return rand()/(double)RAND_MAX;}
int main(){ long bad=0,act=0,n=0,sw=0; double worstline=0,worstjump=0,worstconv=0;
 for(int sc=0;sc<1000;sc++){ srand(sc); memset(hist,0,sizeof hist);memset(kern,0,sizeof kern);t1_used=t2_used=-1;taps=1;memset(jstill,0,sizeof jstill);memset(bypass,0,sizeof bypass);head=ready=still=filtering=started=0;
  double p[4]={R()*300-150,R()*300-150,R()*100-50,0},v[4]={0}; int mode=0,left=0; on=1;keep_path=R()<.5;keep_used=0;time1=R()*40;time2=R()<.3?R()*30:0;
  for(int i=0;i<4;i++){EN[i]=1;HO[i]=0;} double prev[4],previn[4],maxd[4][210]={{0}}; int k=0,wasen[4]={1,1,1,1},line=0; double dir[4],base[4]; int lastact=0;
  for(int c=0;c<4000;c++){
   if(left--<=0){ double r=R(); left=(int)(R()*400); mode=r<.45?1:r<.85?0:2; for(int i=0;i<4;i++)dir[i]=i<3?R()-.5:0; line=0;
     if(R()<.1)time1=R()*80-5; if(R()<.05)time1=0.0/0.0; if(R()<.1)time2=R()<.5?0:R()*40; if(R()<.1)on=!on; if(R()<.05)keep_path=!keep_path; 
     if(R()<.15){int q=rand()%3;HO[q]=!HO[q];} if(R()<.15){int e=R()<.8;for(int i=0;i<4;i++)EN[i]=e;} }
   double sp=mode==1?(.5*(1-cos(2*M_PI*(left%200)/200.))):0;
   for(int i=0;i<4;i++){ previn[i]=p[i]; if(!EN[i])p[i]+=(R()-.5)*1e-4; else p[i]+=mode==2?(i==0?sp:0):sp*dir[i]; I[i]=p[i]; }
   step(); n++; act+=active; if(active!=lastact){sw++;lastact=active;}
   for(int i=0;i<4;i++){ double d=fabs(p[i]-previn[i]); maxd[i][c%210]=d; double m=0;for(int j=0;j<210;j++)if(maxd[i][j]>m)m=maxd[i][j];
     if(!(O[i]==O[i])){bad++;printf("nan\n");return 1;}
     if(c&&EN[i]&&wasen[i]){double e=fabs(O[i]-prev[i])-m*(keep_used?1.7:1); if(e>worstjump)worstjump=e; if(e>1e-9){bad++; if(bad<5)printf("jump sc%d c%d j%d %g\n",sc,c,i,e);}}
     if(!EN[i]&&O[i]!=p[i]){bad++; if(bad<5)printf("disabled sc%d c%d\n",sc,c);}
     if(still>=taps&&O[i]!=p[i]){bad++; if(bad<5)printf("rest sc%d c%d %g\n",sc,c,O[i]-p[i]);}
     prev[i]=O[i]; wasen[i]=EN[i]; }
  } }
 { long hb=0,ha=0,hoff=0; for(int sc=0;sc<5000;sc++){ srand(sc+9); memset(hist,0,sizeof hist);t1_used=t2_used=-1;taps=1;memset(jstill,0,sizeof jstill);memset(bypass,0,sizeof bypass);head=ready=still=filtering=started=0;on=1;keep_path=sc&1;keep_used=0;
   time1=R()*64;time2=R()<.5?R()*64:0;for(int i=0;i<4;i++){EN[i]=1;HO[i]=0;I[i]=R()*100;} double y0=I[1],x=I[0]; int pre=220+R()*200,hs=pre+R()*60,he=hs+210+R()*200,early=(int)(R()*5)-2,jogy=R()<.8,movx=R()<.3;
   for(int c=0;c<he+400;c++){ if(jogy&&c>=pre&&c<he+50)I[1]+=.1+.1*R(); if(movx&&c>=pre&&c<hs)I[0]+=.05; HO[0]=c>=hs&&c<he+early; if(c==he)I[0]+=(R()-.5)*300; step(); if(c==he-1)ha+=filtering;
     if(c>=he&&O[0]!=I[0]){hb++; if(hb<4)printf("home step smeared sc%d c%d %g\n",sc,c-he,O[0]-I[0]);} } hoff+=!active; }
   printf("drive homing: smeared %ld, filter still on for the jogging joint in %ld of 5000, not back on after %ld\n",hb,ha,hoff); bad+=hb+hoff; }
 /* convolution and straight line check on a clean run */
 memset(hist,0,sizeof hist);t1_used=t2_used=-1;taps=1;memset(jstill,0,sizeof jstill);memset(bypass,0,sizeof bypass);head=ready=still=filtering=started=0;on=1;keep_path=keep_used=0;time1=25;time2=12.5;memset(bypass,0,sizeof bypass);for(int i=0;i<4;i++){EN[i]=1;HO[i]=0;}
 static double X[5000]; for(int c=0;c<5000;c++){ double t=c<500?0:(c-500)*1e-3; double x=c<500?0:30*sin(t*5)+0.3*sin(t*300); X[c]=x; I[0]=x;I[1]=2*x+7;I[2]=-.5*x;I[3]=3; step();
  if(c>=500){ double y=0; for(int a=0;a<25;a++)for(int b=0;b<13;b++){ int q=c-a-b; y+=(1/25.)*(b<12?1/12.5:.5/12.5)*(q<0?0:X[q]); } double e=fabs(y-O[0]); if(e>worstconv)worstconv=e; double l=fabs(O[1]-2*O[0]-7)+fabs(O[2]+.5*O[0])+fabs(O[3]-3); if(l>worstline)worstline=l; } }
 /* an arc at constant speed must keep its radius, and the frame frequency must be gone */
 double wr[2]={0},wg[2]={0}; for(int kp=0;kp<2;kp++)for(int q=0;q<200;q++){ srand(q); double T=5+R()*59,Rr=2+R()*20,w=(20+R()*80)/Rr; if(w*T*1e-3>.5)w=.5/(T*1e-3);
  memset(hist,0,sizeof hist);t1_used=t2_used=-1;taps=1;memset(bypass,0,sizeof bypass);head=ready=still=filtering=started=0;keep_path=kp;keep_used=0;time1=T;time2=0;
  double e=0; for(int c=0;c<900;c++){ double a=c<300?0:(c-300)*1e-3*w; I[0]=Rr*cos(a);I[1]=Rr*sin(a);I[2]=c<300?0:sin(2*M_PI*(c-300)/T); step(); if(c>600){double d=fabs(hypot(O[0],O[1])-Rr)*1000; if(d>e)e=d; if(T==(int)T||1){double g=fabs(O[2]);if(g>wg[kp])wg[kp]=g;}} }
  if(e>wr[kp])wr[kp]=e; }
 printf("arc radius error, worst of 200: plain %.1f um, keep-path %.2f um; frame frequency left: plain %.3f, keep-path %.3f\n",wr[0],wr[1],wg[0],wg[1]); bad+=wr[1]>wr[0]*.05||wg[1]>wg[0]*5/3+1e-3; /* the gains add up to 5/3 */
 printf("cycles %ld active %.0f%% switches %ld  bad %ld  worst jump beyond input %g  conv err %g  line err %g  delay %g ms\n",n,100.*act/n,sw,bad,worstjump,worstconv,worstline,delay_ms); return bad||worstconv>1e-9||worstline>1e-9; }
