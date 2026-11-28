// Built-in hand-written RAG evaluation datasets (same content as evals/rag_dataset_*.json).
// A chunk is "relevant" when it contains at least one fact; each fact is a list of alternative spellings.
export type RagItem = { id: string; question: string; answerable: boolean; facts?: string[][]; answer_must_include?: string[][] }

const resume: RagItem[] = [
 {
  "id": "r01",
  "question": "In which city is Gaurav based?",
  "answerable": true,
  "facts": [
   [
    "Jaipur"
   ]
  ],
  "answer_must_include": [
   [
    "Jaipur"
   ]
  ]
 },
 {
  "id": "r02",
  "question": "Which company is Gaurav interning at and since when?",
  "answerable": true,
  "facts": [
   [
    "Regex Software Services"
   ],
   [
    "2025 - Present"
   ]
  ],
  "answer_must_include": [
   [
    "Regex"
   ],
   [
    "2025"
   ]
  ]
 },
 {
  "id": "r03",
  "question": "What is Gaurav's degree and CGPA?",
  "answerable": true,
  "facts": [
   [
    "7.04"
   ],
   [
    "Bachelor of Computer Applications",
    "BCA"
   ]
  ],
  "answer_must_include": [
   [
    "7.04"
   ],
   [
    "BCA",
    "Bachelor of Computer Applications"
   ]
  ]
 },
 {
  "id": "r04",
  "question": "Which vector databases has Gaurav used?",
  "answerable": true,
  "facts": [
   [
    "Pinecone"
   ],
   [
    "Weaviate"
   ],
   [
    "FAISS"
   ]
  ],
  "answer_must_include": [
   [
    "Pinecone"
   ],
   [
    "Weaviate"
   ],
   [
    "FAISS"
   ]
  ]
 },
 {
  "id": "r05",
  "question": "Which LLM powers the Real Estate WhatsApp AI Agent?",
  "answerable": true,
  "facts": [
   [
    "Llama 3.3"
   ]
  ],
  "answer_must_include": [
   [
    "Llama"
   ]
  ]
 },
 {
  "id": "r06",
  "question": "How many classes does the PDF Document Classifier predict?",
  "answerable": true,
  "facts": [
   [
    "6 classes"
   ]
  ],
  "answer_must_include": [
   [
    "6",
    "six"
   ]
  ]
 },
 {
  "id": "r07",
  "question": "How many REST API endpoints did Gaurav deploy during the internship?",
  "answerable": true,
  "facts": [
   [
    "5+ REST API"
   ]
  ],
  "answer_must_include": [
   [
    "5"
   ]
  ]
 },
 {
  "id": "r08",
  "question": "How many n8n workflows did Gaurav automate and how much manual effort did that save?",
  "answerable": true,
  "facts": [
   [
    "7+ production-ready n8n"
   ]
  ],
  "answer_must_include": [
   [
    "7"
   ],
   [
    "50"
   ]
  ]
 },
 {
  "id": "r09",
  "question": "How many records did Gaurav clean and by how much did cleaning time drop?",
  "answerable": true,
  "facts": [
   [
    "50k+ records"
   ]
  ],
  "answer_must_include": [
   [
    "50k"
   ],
   [
    "35"
   ]
  ]
 },
 {
  "id": "r10",
  "question": "Which tools handle versioning and CI/CD in the CNN image classifier project?",
  "answerable": true,
  "facts": [
   [
    "DVC"
   ],
   [
    "GitHub Actions"
   ]
  ],
  "answer_must_include": [
   [
    "DVC"
   ],
   [
    "GitHub Actions"
   ]
  ]
 },
 {
  "id": "r11",
  "question": "Which algorithms does the PDF document classifier use?",
  "answerable": true,
  "facts": [
   [
    "TF-IDF"
   ],
   [
    "Logistic Regression"
   ]
  ],
  "answer_must_include": [
   [
    "TF-IDF"
   ],
   [
    "Logistic Regression"
   ]
  ]
 },
 {
  "id": "r12",
  "question": "List all of Gaurav's projects.",
  "answerable": true,
  "facts": [
   [
    "Real Estate WhatsApp AI Agent"
   ],
   [
    "PDF Document Classifier"
   ],
   [
    "CNN Image Classifier"
   ]
  ],
  "answer_must_include": [
   [
    "Real Estate"
   ],
   [
    "PDF Document Classifier",
    "PDF classifier"
   ],
   [
    "CNN"
   ]
  ]
 },
 {
  "id": "r13",
  "question": "Which certifications does Gaurav hold?",
  "answerable": true,
  "facts": [
   [
    "Deloitte"
   ],
   [
    "IBM"
   ],
   [
    "Kaggle - Python Certificate",
    "Kaggle"
   ]
  ],
  "answer_must_include": [
   [
    "Deloitte"
   ],
   [
    "IBM"
   ],
   [
    "Kaggle"
   ]
  ]
 },
 {
  "id": "r14",
  "question": "What is Gaurav's expected salary?",
  "answerable": false
 },
 {
  "id": "r15",
  "question": "Does Gaurav have Kubernetes experience?",
  "answerable": false
 },
 {
  "id": "r16",
  "question": "How old is Gaurav?",
  "answerable": false
 }
]

const pricing: RagItem[] = [
 {
  "id": "p01",
  "question": "How much is the Northwind Analytics Growth plan per user per month?",
  "answerable": true,
  "facts": [
   [
    "Growth 59"
   ]
  ],
  "answer_must_include": [
   [
    "59"
   ]
  ]
 },
 {
  "id": "p02",
  "question": "How much is the Contoso Insights Basic plan per user per month?",
  "answerable": true,
  "facts": [
   [
    "Basic 19"
   ]
  ],
  "answer_must_include": [
   [
    "19"
   ]
  ]
 },
 {
  "id": "p03",
  "question": "Which Northwind plans have a free trial and how long is it?",
  "answerable": true,
  "facts": [
   [
    "14-day free trial on Starter and Growth"
   ]
  ],
  "answer_must_include": [
   [
    "Starter"
   ],
   [
    "Growth"
   ],
   [
    "14"
   ]
  ]
 },
 {
  "id": "p04",
  "question": "Which Contoso plan has a free trial and for how many days?",
  "answerable": true,
  "facts": [
   [
    "30-day free trial on the Team"
   ]
  ],
  "answer_must_include": [
   [
    "Team"
   ],
   [
    "30"
   ]
  ]
 },
 {
  "id": "p05",
  "question": "What annual billing discount does Northwind give?",
  "answerable": true,
  "facts": [
   [
    "15 percent discount on every Northwind"
   ]
  ],
  "answer_must_include": [
   [
    "15"
   ]
  ]
 },
 {
  "id": "p06",
  "question": "Does Contoso Basic get an annual billing discount?",
  "answerable": true,
  "facts": [
   [
    "Basic has no annual discount"
   ]
  ],
  "answer_must_include": [
   [
    "no annual",
    "no discount",
    "not",
    "does not",
    "no "
   ]
  ]
 },
 {
  "id": "p07",
  "question": "What is the minimum contract size for Northwind Scale?",
  "answerable": true,
  "facts": [
   [
    "Minimum contract for Scale is 10"
   ]
  ],
  "answer_must_include": [
   [
    "10"
   ]
  ]
 },
 {
  "id": "p08",
  "question": "What is the minimum number of users for Contoso Enterprise?",
  "answerable": true,
  "facts": [
   [
    "Enterprise requires a minimum of 25"
   ]
  ],
  "answer_must_include": [
   [
    "25"
   ]
  ]
 },
 {
  "id": "p09",
  "question": "What is the cheapest plan with SSO at each vendor?",
  "answerable": true,
  "facts": [
   [
    "Cheapest plan with SSO"
   ]
  ],
  "answer_must_include": [
   [
    "Scale"
   ],
   [
    "Team"
   ]
  ]
 },
 {
  "id": "p10",
  "question": "What is the cheapest plan overall and what does it cost?",
  "answerable": true,
  "facts": [
   [
    "Basic, 19 USD"
   ]
  ],
  "answer_must_include": [
   [
    "Basic"
   ],
   [
    "19"
   ]
  ]
 },
 {
  "id": "p11",
  "question": "For a team of 20 needing SSO, what is the monthly cost at each vendor with the annual discount?",
  "answerable": true,
  "facts": [
   [
    "1,683"
   ],
   [
    "882"
   ]
  ],
  "answer_must_include": [
   [
    "1,683",
    "1683"
   ],
   [
    "882"
   ]
  ]
 },
 {
  "id": "p12",
  "question": "Which security certifications does Northwind report?",
  "answerable": true,
  "facts": [
   [
    "ISO 27001"
   ]
  ],
  "answer_must_include": [
   [
    "ISO 27001"
   ]
  ]
 },
 {
  "id": "p13",
  "question": "How much is the Contoso Insights Enterprise plan per user per month?",
  "answerable": true,
  "facts": [
   [
    "Enterprise 129"
   ]
  ],
  "answer_must_include": [
   [
    "129"
   ]
  ]
 },
 {
  "id": "p14",
  "question": "What is Contoso Insights' customer support phone number?",
  "answerable": false
 },
 {
  "id": "p15",
  "question": "Does Northwind offer a student discount?",
  "answerable": false
 }
]

export const RAG_DATASETS: { key: string; label: string; hint: string; items: RagItem[] }[] = [
  { key: 'resume', label: 'Gaurav_Gocher.pdf (resume) - 16 questions', hint: 'Upload Gaurav_Gocher.pdf in Knowledge first.', items: resume },
  { key: 'pricing', label: 'pricing_comparison_test.pdf - 15 questions', hint: 'Upload the pricing comparison PDF in Knowledge first.', items: pricing },
]