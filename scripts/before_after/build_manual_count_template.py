"""Clone the manual count workbook structure with observation cells blanked."""
from __future__ import annotations
import argparse, zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT=Path(__file__).resolve().parents[2]
NS={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
ET.register_namespace('',NS['m'])
ET.register_namespace('r','http://schemas.openxmlformats.org/officeDocument/2006/relationships')
ET.register_namespace('mc','http://schemas.openxmlformats.org/markup-compatibility/2006')
ET.register_namespace('x14ac','http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac')
ET.register_namespace('xr','http://schemas.microsoft.com/office/spreadsheetml/2014/revision')
ET.register_namespace('xr2','http://schemas.microsoft.com/office/spreadsheetml/2015/revision2')
ET.register_namespace('xr3','http://schemas.microsoft.com/office/spreadsheetml/2016/revision3')

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--source',default='data/ground_truth/26-1111_무단횡단.xlsx');ap.add_argument('--output',default='data/ground_truth/templates/manual_pedestrian_volume_and_jaywalking_v3.xlsx');args=ap.parse_args()
    src=ROOT/args.source;dst=ROOT/args.output
    if dst.exists():raise FileExistsError(dst)
    dst.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(src) as zin:
        entries={name:zin.read(name) for name in zin.namelist()}
    sheet=ET.fromstring(entries['xl/worksheets/sheet1.xml'])
    sheet.set('xmlns:xr2','http://schemas.microsoft.com/office/spreadsheetml/2015/revision2')
    sheet.set('xmlns:xr3','http://schemas.microsoft.com/office/spreadsheetml/2016/revision3')
    blank={'C4','C5','C6','E4','E5','E6'}
    for cell in sheet.findall('.//m:c',NS):
        ref=cell.get('r')
        if ref in blank:
            cell.attrib.pop('t',None)
            for child in list(cell):cell.remove(child)
        elif ref in {'C7','E7','E9'}:
            for value in cell.findall('m:v',NS):cell.remove(value)
    entries['xl/worksheets/sheet1.xml']=ET.tostring(sheet,encoding='utf-8',xml_declaration=True)
    with zipfile.ZipFile(dst,'w',zipfile.ZIP_DEFLATED) as zout:
        for name,data in entries.items():zout.writestr(name,data)
    print(dst.relative_to(ROOT))
if __name__=='__main__':main()
