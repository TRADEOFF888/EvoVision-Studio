"""Input transfer declarations, inspected before any generic pixel decoder.

PQ/HLG are deliberately unsupported until reference-white/display semantics are
implemented. Neither manual sRGB interpretation nor a lower-priority ICC may
silently turn such an input into ordinary SDR.
"""
import json
import re
import struct
import zlib

PNG_SIGNATURE=b'\x89PNG\r\n\x1a\n'
HDR_NAME=re.compile(r'(?i)(?:(?<![a-z])PQ(?![a-z])|(?<![a-z])HLG(?![a-z])|ST[ ._-]*2084|SMPTE[ ._-]*(?:ST[ ._-]*)?2084|ARIB[ ._-]*(?:STD[ ._-]*)?B[ ._-]*67|perceptual[ _-]*quantizer|hybrid[ _-]*log[ _-]*gamma|\b(?:BT|Rec)[ ._-]*2100(?:\b|(?=PQ|HLG)))')
COLOR_KEYS={'transferfunction','transfercharacteristics','transfer','eotf','oetf','colorspace','colourspace','encoding','colorencoding','colourencoding','cicp'}

def unsupported_hdr(label, value):
    raise ValueError('unsupported_hdr_encoding: '+label+' declares '+str(value)[:80]+'. PQ/HLG decoding and HDR gain-map reconstruction are not implemented; export an explicitly linear-sRGB float TIFF/EXR instead. Original file is unchanged.')

def check_transfer(value,label):
    if value in (2084,'2084'):unsupported_hdr(label,'PQ / ST 2084')
    if isinstance(value,(int,float)) and value in (16,18):unsupported_hdr(label,'PQ (16)' if value==16 else 'HLG (18)')
    if isinstance(value,str) and value.strip() in ('16','18'):unsupported_hdr(label,'PQ (16)' if value.strip()=='16' else 'HLG (18)')
    if isinstance(value,str) and HDR_NAME.search(value):unsupported_hdr(label,value)

def check_cicp(value,label,strict=False):
    if len(value)!=4:raise ValueError('Invalid '+label+': CICP requires four bytes.')
    p,t,m,r=map(int,value)
    if t in (16,18):unsupported_hdr(label,'PQ / ST 2084' if t==16 else 'HLG / ARIB STD-B67')
    if strict and (p not in (1,9,12) or t not in (8,13) or m!=0 or r!=1):
        raise ValueError('unsupported_cicp: '+label+' primaries/transfer/matrix/range '+str([p,t,m,r])+'. Supported cICP is full-range RGB BT.709/BT.2020/Display-P3 with linear or sRGB transfer; PQ/HLG is unsupported.')
    return {'primaries':p,'transfer':t,'matrix':m,'fullRange':r}

def check_declared_metadata(value,label):
    """Only colour-declaration fields, not arbitrary captions containing 'PQ'."""
    if isinstance(value,dict):
        for key,item in value.items():
            clean=re.sub('[^a-z0-9]','',str(key).lower()).split('}')[-1]
            # XML-like namespaces are allowed on known metadata keys.
            relevant=clean in COLOR_KEYS or any(clean.endswith(k) for k in ('transferfunction','transfercharacteristics','colorspace','colourspace'))
            if relevant:
                if clean.endswith('cicp') and isinstance(item,(list,tuple)) and len(item)==4:check_cicp(item,label+'/'+str(key))
                elif clean.endswith('cicp') and isinstance(item,str) and len(re.findall(r'\d+',item))==4:check_cicp([int(x) for x in re.findall(r'\d+',item)],label+'/'+str(key))
                else:check_transfer(item,label+'/'+str(key))
            if isinstance(item,(dict,list,tuple)):check_declared_metadata(item,label+'/'+str(key))
        return
    if isinstance(value,(list,tuple)):
        for item in value:check_declared_metadata(item,label)
        return
    if isinstance(value,bytes):value=value.decode('utf-8',errors='ignore')
    if not isinstance(value,str):return
    if any(marker in value.lower() for marker in ('ns.adobe.com/hdr-gain-map/','hdrgm:version','urn:iso:std:iso:ts:21496','hdrgainmap','hdr_gain_map')):unsupported_hdr(label,'HDR gain map')
    try:
        parsed=json.loads(value)
    except (ValueError,TypeError):parsed=None
    if isinstance(parsed,(dict,list)):check_declared_metadata(parsed,label);return
    # XML attributes/elements and plain named key=value headers.
    pattern=r'(?i)(?:[\w.-]+:)?(?:transfer[_ -]?(?:function|characteristics)|colorspace|colourspace|color[_ -]?space|encoding|eotf|oetf)\s*[\"\']?\s*(?:=|:|>)\s*[\"\']?([^\"\'<>\r\n]{1,160})'
    for match in re.finditer(pattern,value):check_transfer(match.group(1),label)

def check_icc(profile):
    if not profile:return
    if len(profile)<132:raise ValueError('Truncated ICC profile.')
    count=struct.unpack_from('>I',profile,128)[0]
    if count>4096 or 132+count*12>len(profile):raise ValueError('Invalid ICC tag directory.')
    for i in range(count):
        tag,offset,size=struct.unpack_from('>4sII',profile,132+i*12)
        if offset+size>len(profile):raise ValueError('Truncated ICC tag.')
        data=profile[offset:offset+size]
        if tag==b'cicp':
            if len(data)!=12 or data[:4]!=b'cicp' or data[4:8]!=b'\0'*4:raise ValueError('Invalid ICC cicp tag.')
            check_cicp(data[8:12],'ICC cicp')
        if tag==b'desc':
            names=[]
            if data[:4]==b'desc' and len(data)>=12:
                n=struct.unpack_from('>I',data,8)[0];names.append(data[12:12+n].decode('ascii',errors='ignore'))
            elif data[:4]==b'mluc' and len(data)>=16:
                n,record=struct.unpack_from('>II',data,8)
                if n>4096 or record<12 or 16+n*record>len(data):raise ValueError('Invalid ICC profile description.')
                for j in range(n):
                    size,at=struct.unpack_from('>II',data,16+j*record+4)
                    if at+size>len(data):raise ValueError('Truncated ICC profile description.')
                    names.append(data[at:at+size].decode('utf-16-be',errors='ignore'))
            for name in names:check_transfer(name,'ICC profile description')

def inspect_container(payload):
    """Allow only containers whose relevant declarations this backend can inspect."""
    png=payload.startswith(PNG_SIGNATURE)
    allowed=png or payload.startswith(b'\xff\xd8\xff') or payload[:4] in (b'II*\0',b'MM\0*',b'II+\0',b'MM\0+') or payload.startswith(b'BM') or payload[:4]==b'\x76\x2f\x31\x01' or payload.startswith((b'#?RADIANCE',b'#?RGBE')) or payload[:4]==b'RIFF' and payload[8:12]==b'WEBP'
    if not allowed:raise ValueError('Unsupported image container. AVIF/HEIF/JPEG-XL and uninspected HDR containers are not supported; use PNG/JPEG/TIFF/WebP/BMP/RGB EXR/Radiance RGBE.')
    if payload.startswith((b'#?RADIANCE',b'#?RGBE')):check_declared_metadata(payload[:16384].split(b'\n\n',1)[0],'Radiance header')
    if not png:return None
    result={};at=8;saw_data=False;finished=False
    sizes={b'cICP':4,b'gAMA':4,b'cHRM':32,b'sRGB':1,b'mDCV':24,b'cLLI':8}
    checked=set(sizes)|{b'iCCP',b'tEXt',b'zTXt',b'iTXt'}
    while at+12<=len(payload):
        size=struct.unpack_from('>I',payload,at)[0];kind=payload[at+4:at+8];end=at+12+size
        if end>len(payload):raise ValueError('Truncated PNG chunk.')
        data=payload[at+8:at+8+size]
        if kind in checked:
            actual=zlib.crc32(kind+data)&0xffffffff;expected=struct.unpack_from('>I',payload,at+8+size)[0]
            if actual!=expected:raise ValueError('Invalid PNG colour/metadata CRC: '+kind.decode('ascii'))
            if kind in sizes or kind==b'iCCP':
                if kind in sizes and size!=sizes[kind] or kind in result:raise ValueError('Invalid or duplicate PNG colour chunk: '+kind.decode('ascii'))
                if saw_data:raise ValueError('PNG colour metadata must precede image data: '+kind.decode('ascii'))
                result[kind]=data
                if kind==b'iCCP':
                    name_end=data.find(b'\0')
                    if not 1<=name_end<=79 or len(data)<=name_end+2 or data[name_end+1]!=0:raise ValueError('Invalid PNG ICC compression declaration.')
                    try:
                        decoder=zlib.decompressobj();profile=decoder.decompress(data[name_end+2:],1_048_577)
                        if len(profile)>1_048_576 or not decoder.eof:raise ValueError('PNG ICC profile exceeds the supported size or is truncated.')
                    except zlib.error as exc:raise ValueError('Invalid PNG ICC compression.') from exc
                    check_icc(profile)
        if kind==b'IDAT':saw_data=True
        if kind==b'IEND':finished=True;break
        at=end
    if not finished:raise ValueError('PNG image is missing its final chunk.')
    if b'cICP' in result:result['cicp']=check_cicp(result[b'cICP'],'PNG cICP',strict=True)
    elif b'mDCV' in result or b'cLLI' in result:
        raise ValueError('unsupported_hdr_metadata: PNG mastering/content-light metadata without cICP does not identify a supported transfer function.')
    if b'gAMA' in result:
        gamma=struct.unpack('>I',result[b'gAMA'])[0]/100000
        if gamma<=0:raise ValueError('Invalid PNG gamma.')
        result['gamma']=gamma
    if b'cHRM' in result:
        values=struct.unpack('>8I',result[b'cHRM']);result['chromaticities']=tuple(x/100000 for x in values[2:]+values[:2])
    if b'sRGB' in result and result[b'sRGB'][0]>3:raise ValueError('Invalid PNG sRGB intent.')
    return result
