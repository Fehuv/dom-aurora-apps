package org.domaurora.phoneremote;

import java.net.URI;
import java.util.Locale;

final class BridgeScope {
    final String origin;
    private BridgeScope(String value) { origin=value; }
    static BridgeScope parse(String raw) {
        try {
            URI u=new URI(raw.trim());
            String scheme=u.getScheme(),host=u.getHost();
            if(scheme==null||host==null||u.getUserInfo()!=null||u.getQuery()!=null||u.getFragment()!=null)return null;
            if(!u.getPath().isEmpty()&&!u.getPath().equals("/"))return null;
            scheme=scheme.toLowerCase(Locale.ROOT);host=host.toLowerCase(Locale.ROOT);
            if(!scheme.equals("https")&&!(scheme.equals("http")&&privateHost(host)))return null;
            int port=u.getPort();
            if(port==0||port>65535)return null;
            if((scheme.equals("http")&&port==80)||(scheme.equals("https")&&port==443))port=-1;
            return new BridgeScope(scheme+"://"+host+(port==-1?"":":"+port));
        }catch(Exception e){return null;}
    }
    private static boolean privateHost(String host){
        if(host.endsWith(".local")&&host.matches("[a-z0-9.-]+"))return true;
        String[] parts=host.split("\\.",-1);
        if(parts.length!=4)return false;
        int[] n=new int[4];
        try{for(int i=0;i<4;i++){if(!parts[i].matches("0|[1-9][0-9]{0,2}"))return false;n[i]=Integer.parseInt(parts[i]);if(n[i]>255)return false;}}
        catch(NumberFormatException e){return false;}
        return n[0]==10||n[0]==192&&n[1]==168||n[0]==172&&n[1]>=16&&n[1]<=31;
    }
    boolean sameOrigin(String raw){
        try{
            URI u=new URI(raw);
            if(u.getScheme()==null||u.getRawAuthority()==null||u.getUserInfo()!=null)return false;
            BridgeScope b=parse(u.getScheme()+"://"+u.getRawAuthority());
            return b!=null&&origin.equals(b.origin);
        }catch(Exception e){return false;}
    }
    boolean dashboard(String raw){
        if(!sameOrigin(raw))return false;
        try{
            String p=new URI(raw).getPath();
            return java.util.Set.of("/aurora-palace-lab","/aurora-palace-lab/demo","/aurora-palace-lab/doorbell-v2","/grafinia-palace","/grafinia-palace/home").contains(p);
        }catch(Exception e){return false;}
    }
}
