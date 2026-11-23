"""Build-time only: fetch pinned public weights, export a CPU ONNX model."""
import hashlib, json, os
from pathlib import Path
import urllib.request

ROOT=Path(__file__).resolve().parents[1]
REV='5d660ed2aa9da482bf2d99c6bc8cf2ce66758f6a'
MODEL='shibing624/bert4ner-base-chinese'
cache=ROOT/'artifacts'/'ner-source'; cache.mkdir(parents=True,exist_ok=True)
dest=ROOT/'resources'/'ner'; dest.mkdir(parents=True,exist_ok=True)
for name in ['config.json','model.safetensors','special_tokens_map.json','tokenizer_config.json','vocab.txt','README.md']:
    target=cache/name
    if not target.exists():
        print('Downloading',name,flush=True)
        urllib.request.urlretrieve(f'https://huggingface.co/{MODEL}/resolve/{REV}/{name}',target)
os.environ['HF_HUB_OFFLINE']='1'; os.environ['TRANSFORMERS_OFFLINE']='1'
import torch
from transformers import AutoTokenizer, AutoModelForTokenClassification
from onnxruntime.quantization import quantize_dynamic, QuantType
tokenizer=AutoTokenizer.from_pretrained(cache,local_files_only=True)
tokenizer.backend_tokenizer.save(str(dest/'tokenizer.json'))
model=AutoModelForTokenClassification.from_pretrained(cache,local_files_only=True).eval()
inputs=tokenizer('原告张三与杭州测试有限公司签订合同。',return_tensors='pt')
names=['input_ids','attention_mask','token_type_ids']
fp=cache/'model-fp32.onnx'
print('Exporting ONNX',flush=True)
torch.onnx.export(model,tuple(inputs[n] for n in names),str(fp),input_names=names,output_names=['logits'],dynamic_axes={**{n:{0:'batch',1:'sequence'} for n in names},'logits':{0:'batch',1:'sequence'}},opset_version=17,dynamo=False)
quantize_dynamic(str(fp),str(dest/'model.onnx'),weight_type=QuantType.QInt8)
(dest/'config.json').write_bytes((cache/'config.json').read_bytes())
(dest/'MODEL_CARD.md').write_bytes((cache/'README.md').read_bytes())
sources={name:hashlib.sha256((cache/name).read_bytes()).hexdigest() for name in ['config.json','model.safetensors','vocab.txt']}
(dest/'provenance.json').write_text(json.dumps({'model':MODEL,'revision':REV,'license':'Apache-2.0','sources':sources,'quantization':'ONNX dynamic QInt8'},indent=2),encoding='utf-8')
print('NER model ready',flush=True)
