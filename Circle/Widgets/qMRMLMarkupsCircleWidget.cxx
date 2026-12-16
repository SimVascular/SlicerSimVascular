/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#include "qMRMLMarkupsCircleWidget.h"
#include "ui_qMRMLMarkupsCircleWidget.h"

// MRML Nodes includes
#include "vtkMRMLMarkupsCircleNode.h"

// VTK includes
#include <vtkWeakPointer.h>

// --------------------------------------------------------------------------
class qMRMLMarkupsCircleWidgetPrivate : public Ui_qMRMLMarkupsCircleWidget
{
  Q_DECLARE_PUBLIC(qMRMLMarkupsCircleWidget);

protected:
  qMRMLMarkupsCircleWidget* const q_ptr;

public:
  qMRMLMarkupsCircleWidgetPrivate(qMRMLMarkupsCircleWidget* object);
  void setupUi(qMRMLMarkupsCircleWidget*);

  vtkWeakPointer<vtkMRMLMarkupsCircleNode> MarkupsCircleNode;
};

// --------------------------------------------------------------------------
qMRMLMarkupsCircleWidgetPrivate::qMRMLMarkupsCircleWidgetPrivate(qMRMLMarkupsCircleWidget* object)
  : q_ptr(object)
{
}

// --------------------------------------------------------------------------
void qMRMLMarkupsCircleWidgetPrivate::setupUi(qMRMLMarkupsCircleWidget* widget)
{
  Q_Q(qMRMLMarkupsCircleWidget);

  this->Ui_qMRMLMarkupsCircleWidget::setupUi(widget);
  this->circleCollapsibleButton->setVisible(false);
}

// --------------------------------------------------------------------------
qMRMLMarkupsCircleWidget::qMRMLMarkupsCircleWidget(QWidget* parent)
  : Superclass(parent)
  , d_ptr(new qMRMLMarkupsCircleWidgetPrivate(this))
{
  this->setup();
}

// --------------------------------------------------------------------------
qMRMLMarkupsCircleWidget::~qMRMLMarkupsCircleWidget() = default;

// --------------------------------------------------------------------------
void qMRMLMarkupsCircleWidget::setup()
{
  Q_D(qMRMLMarkupsCircleWidget);
  d->setupUi(this);
}
// --------------------------------------------------------------------------
void qMRMLMarkupsCircleWidget::updateWidgetFromMRML()
{
  Q_D(qMRMLMarkupsCircleWidget);

  if (!this->canManageMRMLMarkupsNode(d->MarkupsCircleNode))
  {
    d->circleCollapsibleButton->setVisible(false);
    return;
  }

  d->circleCollapsibleButton->setVisible(true);

  if (d->MarkupsCircleNode->GetNumberOfControlPoints() < 2)
  {
    d->radiusValueLabel->setText("-");
    return;
  }

  d->radiusValueLabel->setText(QString::number(d->MarkupsCircleNode->GetRadiusWorld(), 'f', 2));
}

//-----------------------------------------------------------------------------
bool qMRMLMarkupsCircleWidget::canManageMRMLMarkupsNode(vtkMRMLMarkupsNode* markupsNode) const
{
  Q_D(const qMRMLMarkupsCircleWidget);

  vtkMRMLMarkupsCircleNode* circleNode = vtkMRMLMarkupsCircleNode::SafeDownCast(markupsNode);
  if (!circleNode)
  {
    return false;
  }

  return true;
}

// --------------------------------------------------------------------------
void qMRMLMarkupsCircleWidget::setMRMLMarkupsNode(vtkMRMLMarkupsNode* markupsNode)
{
  Q_D(qMRMLMarkupsCircleWidget);

  d->MarkupsCircleNode = vtkMRMLMarkupsCircleNode::SafeDownCast(markupsNode);
  this->setEnabled(markupsNode != nullptr);
}
